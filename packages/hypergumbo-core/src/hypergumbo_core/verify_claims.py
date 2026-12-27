# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security claim verification against I/O boundary and taint-flow analysis.

Loads security claims from a YAML file, checks each claim against either the
boundary map (ADR-0016) or taint-flow results (ADR-0017), and returns verdicts.

Claim Format
------------
A claims file has three permitted top-level keys (``_ALLOWED_TOP_LEVEL_KEYS``):

- ``claims``: the claim list, described below.
- ``extra_catalogs``: project-local taint/IO catalogue paths (``sources``,
  ``sinks``, ``sanitizers``, ``io_primitives``) that travel with the
  repository. Relative paths resolve against the claims-file directory.
  Loaded by ``load_extra_catalog_paths``.
- ``analysis_scope``: opt-in denominator narrowing. ``shipped_artifact``
  restricts nodes and edges to the packaged source roots derived from
  ``pyproject.toml`` files, so repo tooling does not have to be adjudicated
  to prove a claim about the shipped artifact. Loaded by
  ``load_analysis_scope`` / ``shipped_artifact_roots``.

Each claim in ``claims`` specifies:

- ``id``: Unique identifier (e.g., SC-001)
- ``text``: Human-readable description of the security property
- ``constraint``: What to check — one of:

  **Boundary constraint** (ADR-0016):
  - ``boundary``: Which I/O boundary type to check (e.g., "net_send")
  - ``must_not_exist``: If true, the boundary must have zero chains
  - ``max_chains``: Maximum allowed chain count for the boundary (0 or more)

  **Taint-flow constraint** (ADR-0017):
  - ``taint_flow``: Sub-object with taint-flow verification parameters
    - ``source_taint``: Taint label that must not reach the sink zone
    - ``prohibited_sink_zone``: Zone where tainted data must not arrive
    - ``allowed_sanitizers``: List of sanitizer qualified names (optional).
      Accepted as a key (its value is not type-checked), but no verdict
      consults it yet: a flow counts as sanitized only through the taint
      catalogue's sanitizers.
    - ``include_command_line``: Count flows whose source is the program's
      own command line (optional, default false; anything but true or
      false raises :class:`ClaimsFileError`). By default those flows are
      left out of the verdict and disclosed as ``command_line_flows``.

Verdict Types
-------------
- ``confirmed``: Claim was actively checked and held (no violations found)
- ``confirmed_with_caveats``: Clean, but the clean answer rests on something
  the reader must see — for example a sanitizer supplied by the analysed
  repository, or named opaque launch sites (see Caveats below for every
  kind). Carries a structured ``caveats`` list and exits **3** (ADR-0016 §4).
  A consumer testing ``verdict == "confirmed"`` will not see these; use
  ``CONFIRMING_VERDICTS``.
- ``violated``: Specific evidence contradicts the claim
- ``inconclusive``: Verification couldn't be trusted — no machine-checkable
  constraint, a language with no catalogue, or the I/O analysis was blind to
  the relevant code (empty analysis, or a supported language that produced
  no call edges). Kept distinct from ``confirmed`` to close the
  silent-confirm fall-through (ADR-0033 Phase 3; WI-kajil / INV-bitig).
  Exits **4**. Input the command cannot use is NOT a verdict: it is refused before any
  verdict exists (exit 2, below).

Exit codes
----------
``EXIT_CONFIRMED`` 0, ``EXIT_VIOLATED`` 1, ``EXIT_BAD_INPUT`` 2,
``EXIT_CONFIRMED_WITH_CAVEATS`` 3 and ``EXIT_INCONCLUSIVE`` 4, no two equal.
:func:`exit_code_for_verdicts` applies
``VERDICT_EXIT_PRECEDENCE``: any ``violated`` wins, then ``inconclusive``,
then ``confirmed_with_caveats``. Bad input -- a claims file that is missing,
unreadable, invalid or holds no claims, a ``--input`` map that is missing or
not a usable behavior map, a catalogue that does not load -- exits 2 before
any verdict is computed, so it never combines with a verdict code. Two codes
are ``cli.main``'s, for every command: 70 for an internal error and 141 for a
broken pipe (WI-nidun), so 1 means a violated claim and nothing else.

For taint-flow claims the adjudication travels with the verdict rather than
being asserted by this module. Structural analysis produces ``approximate``
confidence; the ADR-0017 §3a data-dependence walk produces ``precise`` where it
confirms a dependence and ``approximate`` everywhere else, including where it
never ran (the ``analysis_method`` field records the separate ``ddg`` /
``ddg_mixed`` / ``structural`` axis). A C++ value-flow finding, which an overlay
run adds, is ``followed`` / ``cxx_value_flow`` and worded by its own rows. A verdict's ``analysis_methods``
breakdown and each evidence row's ``confidence`` / ``analysis_method``
report what actually happened; no confidence label is hardcoded here, so a
``precise`` finding stays distinguishable from a structural one.

Load-time validation
---------------------
``load_claims`` validates the claims file before constructing any ``Claim``
(the META-jurig gate): malformed YAML, an unexpected root/claim/constraint
shape, an unknown field name, or a ``constraint.boundary`` outside the
io-boundaries vocabulary each raise :class:`ClaimsFileError` (→ CLI exit 2)
rather than tracebacking or silently producing a degraded verdict stream. So
does a field of the wrong type (``boundary``, ``source_taint`` and
``prohibited_sink_zone`` must be strings, ``must_not_exist`` a boolean,
``max_chains`` an integer): unchecked, each would crash past the loader into
the CLI's internal-error net, which exits 1, the code for ``violated``, or --
for a string ``must_not_exist`` -- be read as a flag. A claim's ``id`` and
``text`` must be strings and ``max_chains`` 0 or more: a negative limit would
read every boundary as violated (history: WI-nidun). A file with no claims loads to ``[]``
here; the CLI refuses it (exit 2).
``validate_taint_flow_vocabulary`` extends the same discipline to the taint
half (INV-todas): an unresolvable ``source_taint`` or ``prohibited_sink_zone``
raises rather than producing a claim that can never match anything and would
therefore report clean. ``_validate_extra_catalogs`` does the same for the
``extra_catalogs`` block (INV-sisod): an unknown sub-key, a scalar where a
path list belongs, or a non-string list entry raises instead of being
silently discarded (a bare ``None`` sub-key still means "none").

Caveats
-------
Any verdict may carry a structured ``caveats`` list of dicts (``kind``,
``entries``, prose ``detail``). The text renderer prints each dict's
``detail`` and the JSON emits the dict, so both disclose the same text. Most
writers go through ``_merge_caveat``, which folds a repeated kind into one
entry; the two ``CAVEAT_USER_SUPPLIED_SANITIZER`` writers and the four
violated-path writers (each kind at most once) append directly.
On a clean
verdict a non-empty list makes it ``confirmed_with_caveats``;
``CAVEAT_CHOICE_SHAPED_SOURCE``, ``CAVEAT_WITHHELD_COMMUNITY_SANITIZER``,
``CAVEAT_WITHHELD_COMMUNITY_SUMMARY`` and ``CAVEAT_WITHHELD_COMMUNITY_TRUST``
ride a ``violated`` verdict, and caveats
raised on a clean path survive a coverage downgrade to ``inconclusive``
(``_require_coverage_to_confirm``). Sixteen ``CAVEAT_*`` constants exist, plus
one unconstanted kind (``deferred_crossing``). Four are described here:

- ``CAVEAT_USER_SUPPLIED_SANITIZER`` — the clean answer depends on a
  sanitizer, or a function summary, that did not ship with hypergumbo
  rather than the shipped catalogue. A shipped-catalogue sanitizer earns
  plain ``confirmed``.
- ``CAVEAT_OPAQUE_BOUNDARY`` — named launch sites whose *launched program*
  cannot be resolved, and named calls to a shipped non-I/O sink (``eval``,
  ``document.write``) whose evaluated code or written markup cannot be
  followed (INV-dudal). The callee is catalogued and resolved; what is opaque
  is what it goes on to run. This qualifies the verdict only when opacity is the *sole*
  remaining blocker; beside an uncatalogued module the verdict stays
  ``inconclusive``, because the reader could not tell which gap produced
  the silence.
- ``CAVEAT_DISPLACED_SHIPPED_ENTRY`` — a repo-supplied catalogue row
  replaced a shipped row, so the analysis ran against a catalogue the
  repository itself controls.
- ``CAVEAT_UNMATCHED_USER_ROW`` — a source or sink row named for the run,
  bearing on the claim, matched no call and its name could not be verified
  (``unmatched_row_standing``).
- ``CAVEAT_UNTYPED_RECEIVER`` — named call sites reaching a method the
  catalogue declares for *this* boundary, through a receiver whose type the
  analysis could not determine (INV-fibis). Boundary-scoped, and it does NOT
  make coverage incomplete: it qualifies a verdict that is otherwise clean.
  Both arms consume it: the boundary arm and the taint arm
  (``_ARM_TAINT``, ``untyped_receiver_sink_zones``), which discloses the sink
  receivers it could not type (INV-nuhun). Sites whose method name is a known collision
  (the catalogue's ``ambiguous_names``, e.g. ``.replace()``) are still
  disclosed, but listed last in a clause of their own and carried in the
  caveat's ``known_collisions`` field
  (``BoundaryCoverage.untyped_receiver_collisions``, WI-jiful).

The remaining thirteen — ``CAVEAT_ACCESSOR_NAME_RECEIVER``,
``CAVEAT_UNKNOWN_RECEIVER_SCOPE``, ``CAVEAT_COMMUNITY_TYPED_RECEIVER``,
``CAVEAT_ANALYZER_METHOD_CALL_BLIND``,
``CAVEAT_ANALYZER_SUPPRESSED_METHODS``, ``CAVEAT_ANALYZER_CONSTRUCT_BLIND``,
``CAVEAT_SINK_BEFORE_SOURCE_ONLY``, ``CAVEAT_HIGHER_FIDELITY_AVAILABLE``,
``CAVEAT_CHOICE_SHAPED_SOURCE``, ``CAVEAT_UNREACHED_SINK_SHAPES``,
``CAVEAT_WITHHELD_COMMUNITY_SANITIZER``,
``CAVEAT_WITHHELD_COMMUNITY_SUMMARY`` and ``CAVEAT_WITHHELD_COMMUNITY_TRUST``
— are each documented at their own
definition.

A verdict may carry more than one kind at once.

How It Works
------------
1. ``load_claims(path)`` validates and parses the YAML into ``Claim`` objects
2. ``compute_boundary_coverage(raw_edges, ...)`` decides whether a clean
   verdict could be trusted, returning a ``BoundaryCoverage``. Its gates
   (``_call_production_coverage``) set ``complete=False`` with a ``reason``,
   first match wins: no call edges at all; a language that made calls but
   has no I/O catalogue (uncatalogued languages); a supported language that
   produced zero call edges (blind languages); an external module whose
   method rows no emitted call could have matched
   (``method_starved_modules``); opaque sites, which are launches of an
   external program (``_opaque_launch_sites``) and calls to a shipped non-I/O
   sink such as ``eval`` (INV-dudal), fed through one gate as
   ``opaque = launches + sorted(evaluations)`` and marked ``qualifying_only``
   when they are the sole blocker; and calls into modules no catalogue row
   classifies, or that only community rows classify: hypergumbo does not
   vouch for those, so they do not count as examined
   (``_adjudicate_external_modules``, ADR-0047), and the withheld reason
   names the two groups apart (``_unclassified_modules_clause``). When some
   of those
   unclassified modules are third-party dependency source,
   ``_untraced_dependency_clause`` appends to the withheld reason that N of
   them are untraced dependency source whose I/O is unknown, not absent
   (WI-pogar). Every result, complete or not, also carries the qualifying
   disclosures the caveats above are built from (untyped / accessor-name
   receivers, deferred crossings, analyzer blindness declarations,
   load-bearing grants, unused higher-fidelity backends),
   ``untraced_vouched_grants`` (the load-bearing grants an overlay made and
   the built-in catalogue does not), plus ``analysis_fidelity``: language ->
   the pass IDs behind its call edges, ``unattributed`` for an edge with no
   origin.
3. ``verify_claim(claim, boundary_map, coverage)`` checks one boundary claim
   and ``verify_taint_claim(claim, findings, ...)`` one taint-flow claim, each
   returning a ``ClaimVerdict``; both thin wrappers stamp
   ``coverage.analysis_fidelity`` onto the verdict. The taint arm counts only
   production-sourced flows by default: flows sourced in test, mock,
   fixture, benchmark, test-support or migration code, or in a directory
   the analysed repository's ``.hypergumbo.toml`` declares as test input
   (``test_input_dirs``), are left out of
   ``evidence_count`` and counted per rule in ``excluded_flows`` (restored by
   ``include_non_production``). Four further exclusions are disclosed the
   same way: ``sanitized_flows`` (a sanitizer lies on every route),
   ``resource_naming_flows`` (the tainted value only names the resource of a
   sink whose catalogue row takes no content argument),
   ``trusted_sink_flows`` (the project declared the sink ``trust_level:
   trusted``), and ``command_line_flows`` (the source is the program's own
   command line, restored by the claim's ``include_command_line: true``). A
   flow whose ``walk_blocked_by_values`` is exactly
   ``("sink_before_source",)`` cannot carry a ``violated`` verdict alone:
   when every surviving flow is of that shape they are reported as
   ``evidence`` and the verdict is ``confirmed_with_caveats`` with
   ``CAVEAT_SINK_BEFORE_SOURCE_ONLY`` (INV-muhij).
4. ``verify_claims(claims, boundary_map, taint_findings, ...)`` checks all,
   then passes every verdict through ``_require_coverage_to_confirm``, the
   backstop that applies to every constraint kind: given a ``blind_reason``,
   a confirming verdict becomes ``inconclusive`` (caveats kept), or
   ``confirmed_with_caveats`` with an opaque-boundary caveat when named
   opaque sites (program launches, or calls to a shipped non-I/O sink such
   as ``eval``) are the only blocker. Before the gate runs,
   ``_withhold_for_tainted_evaluation`` withdraws the opaque qualification
   for a taint claim whose own label reaches such an evaluation site, so
   that verdict stays ``inconclusive``. ``violated`` is never touched.
   For a taint claim whose source label only a project catalogue declares,
   ``blind_by_source_taint`` substitutes a per-label ``ScopedBlindness``
   that ignores no-catalogue languages the label cannot start in (WI-rusil).
   Straight after the gate, a taint claim over any built-in sink zone
   (``taint.builtin_sink_zones``: the I/O-derived zones such as
   ``database`` and ``subprocess``, plus ``taint_sinks/``'s non-boundary
   zones, ADR-0060) passes through ``_apply_sink_zone_gap``: a present
   language with no sink in the zone, or with only community rows there
   (ADR-0061 ruling 2), withholds a clean verdict, and declared unreached
   shapes qualify it with ``CAVEAT_UNREACHED_SINK_SHAPES`` (INV-pivam). A
   zone only a project catalogue declares is not judged. Next, a clean taint verdict whose label a source value
   was seen leaving through an ``unfollowed_construct`` call site
   (``taint.find_unfollowed_escapes``) is withheld by
   ``_withhold_for_unfollowed_escapes`` (INV-nohob), so when both fire the
   withheld reason is the sink-zone gap's. Then a clean taint verdict whose
   (source label, sink zone) has a flow the §3a walk WITHHELD -- it relied on a
   definition another name may reach (``taint.WithheldFlow``, ADR-0017 §7b)
   -- is withheld by ``_withhold_for_unmodeled_alias``, which also records the
   per-verdict ``withheld_flows`` count. After those,
   :func:`_withhold_for_unseeded_ingress` states the request handlers whose
   arrival nothing represents (WI-fuzik, ADR-0049 ruling 3): a clean verdict
   is withheld, and an already-inconclusive one (such as one the sink-zone
   gap or an escape withheld) gets the reason appended. Each arm reads its
   own list, both built by :func:`unseeded_ingress_handlers` over
   :func:`ingress_candidates`. An ``untrusted_input`` taint verdict reads
   ``unseeded_ingress``: the handlers no builtin or user-vouched source and
   no request-parameter seed represents. A ``net_recv`` boundary verdict
   reads ``unseeded_ingress_boundary``, which keeps the parameter-seeded
   handlers in, because a followed parameter is not a recorded ``net_recv``
   crossing (WI-sosov). Then ``_disclose_scoped_blindness``
   names the set-aside
   languages in ``details``. Last, ``_disclose_untraced_vouch`` appends to a confirming
   verdict's ``details`` the modules that only an overlay's
   ``module_completeness`` grant vouched for, whose source was not traced;
   the category and exit code stay the same (WI-pogar, ADR-0016 §7).
5. ``catalog_provenance`` records which catalogues the verdicts were computed
   against, keeping command-line catalogues apart from the claims file's
   ``extra_catalogs`` (the analysed repository supplying its own grading
   criteria); the CLI puts it in the ``--json`` envelope, and
   ``render_catalog_provenance_text`` renders the same disclosure for text
   output. With only the shipped catalogue it still renders the run-level
   notes (the ``kind_adjudication`` census, shipped community overlays,
   load-bearing completeness grants, each row carrying ``untraced_vouched``,
   the overlay-only subset); the user-supplied block appears only
   when a user catalogue was used. ``tiers`` lists every loaded catalogue file
   (``LoadedCatalogueFile``), not only the flag's and the claims file's, under
   ``CATALOGUE_TIERS`` (``builtin`` / ``community`` / ``yours`` / ``in_repo``;
   ``catalogue_tiers``, ADR-0061 ruling 5): a ``provenance: community`` line
   wins, a shipped file is builtin only when it declares ``provenance:
   builtin`` (any other shipped file is community), a file a command-line
   flag named is ``yours`` wherever it sits, and the rest are placed by
   whether they sit inside the analysed repository (a file inside it also
   carries its git state). ``user_supplied`` is also true when a ``yours``
   / ``in_repo`` file came from the config tiers or a channel directory, and a
   ``module_completeness`` grant in a community file is listed under
   ``withheld_completeness_grants`` whatever path loaded it -- CLI flag,
   claims file, config tier or channel directory -- because the load
   withholds it on every one (INV-lamap), by count and path and never by
   module name, which is the community file's own text; the text report
   lists withheld grants whether or not anything was user-supplied. Only files the run LOADED are
   described: an overlay ``--no-default-overlays`` omitted is listed under
   ``omitted_community_overlays`` (and a text NOTE), never as user-supplied
   input or a withheld grant (INV-dozav); a community taint or
   function-summary file it omitted is listed there too, with its
   ``family``. A taint file or I/O overlay a flag or claims file named that
   declares ``provenance: community`` loaded as a community row, so it is
   listed under ``named_community_files`` (and a text NOTE), never in
   ``layers`` or the user-supplied block, and it does not set
   ``user_supplied``. It changes no verdict.
"""
from __future__ import annotations

from collections.abc import (
    Callable, Iterable, Iterator, Mapping, Sequence, Set as AbstractSet,
)
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Collection, Final, NamedTuple, Optional

if TYPE_CHECKING:
    from .cxx_value_flow import ZoneWording
    from .taint import TaintFlowFinding

import yaml

from .axis_meta_keys import call_family_edge_types
from .call_constructs import is_method_call_at_some_site, reached_row_kind, site_constructs
from .edge_types import is_grpc_rpc_implementation
from .io_primitive_kinds import (
    called_on_a_named_owner,
    reached_through_an_instance,
)
from .io_boundary import (
    KNOWN_IO_BOUNDARIES,
    PRODUCER_OPAQUE_BOUNDARIES,
    BoundaryMap,
    IoBoundaryCatalog,
    boundaries_of,
    analyzed_modules,
    catalog_for_call,
    classify_call,
    is_first_party_module,
    normalize_module_separators,
    unenumerated_disjuncts,
)
from .ir import callee_name_of, symbol_name_slot, symbol_path_slot
from .paths import classify_test_file, is_migration_file


# Schema version for the ``verify-claims --json`` envelope (WI-nulot / INV-gatog).
# 1.0 introduces the top-level object (schema_version + view + verdicts +
# unsupported_taint_languages) replacing the legacy bare JSON array.
# 1.2 adds the per-verdict ``excluded_flows`` disclosure bucket (WI-bifob).
# Additive: every 1.1 key keeps its meaning, and the new key is an empty dict
# when nothing was excluded, so a 1.1 consumer that ignores it still reads a
# correct verdict — but it would UNDERSTATE what the analysis saw, which is
# why this is a version change rather than a silent field addition.
# 1.3 adds the per-verdict ``flow_origins`` breakdown and a per-evidence-row
# ``source_boundary`` (WI-vazal). Also additive, and deliberately so:
# RELABELLING database reads away from ``untrusted_input`` would silently
# change every claim already written against that label. Reporting the split
# instead means no published claim changes meaning and no verdict moves.
# 1.4 adds the per-verdict ``analysis_methods`` breakdown and a per-evidence-row
# ``confidence`` / ``analysis_method`` (INV-karud clause c). Additive, and a
# version change rather than a silent field addition for the same reason 1.2
# was: a 1.3 consumer reading a violated verdict cannot tell a flow the
# ADR-0017 §3a walk confirmed by data dependence from one included by call
# reachability alone, and will keep treating every flow as equally supported.
# 1.5 SPLITS the ``excluded_flows`` bucket keys by which rule fired
# (``test_sourced`` / ``benchmark_sourced`` / ``fixture_sourced`` /
# ``mock_sourced`` / ``test_support_sourced``). NOT purely additive: a consumer
# keyed on the literal ``test_sourced`` sees only genuine test code. Which
# flows are excluded does not change — ``paths.classify_test_file`` IS
# ``is_test_file``, the boolean being defined as "reason is not None" — so
# summing the dict still gives the right total. ``excluded_flows`` and
# ``flow_origins`` are disclosed in the VIOLATED path's ``details`` too.
# 1.6 adds the per-verdict ``sanitized_flows`` count: the propagators emit
# sanitized flows labelled rather than pruning them, so
# ``TaintFlowFinding.sanitized`` is meaningful and those flows are countable.
# Additive: a verdict with no sanitizer on any route reports 0, and a
# sanitized flow never counts toward ``evidence_count``.
# 1.7 adds the top-level ``dataflow_coverage`` block (INV-karud clause a3):
# per-language data-flow capability with the catalog it would serve, a
# findings-by-analysis-method rollup, and ``inclusion_decided_by``. Additive.
# The block answers a question no per-flow field can: ``analysis_method`` says
# how ONE flow was adjudicated, and a reader cannot interpret "structural"
# without knowing whether the language was capable of anything else.
# 1.8 nests ``sanitizer_scope`` inside that block (INV-karud clause b): the
# catalogue's size, the taint categories it can express, the labels a flow must
# carry to be reportable as sanitized at all, and ``same_function_honoured_by``.
# Additive, and it exists because clause (b)'s evidence is unreadable without
# it — the catalogue is entirely cryptographic, so a repository-wide "0
# sanitized flows" can mean the claims' labels and the sanitizers' labels are
# disjoint sets rather than that nothing was protected. It also publishes
# the one shape the call-graph pass structurally cannot honour: a sanitizer
# called in the same function as the source (WI-fasub), which the DDG pass
# honours and which every language without a def/use extractor misses.
# 2.0 adds the ``confirmed_with_caveats`` verdict value and the per-verdict
# ``caveats`` list (INV-pojib b/c). NOT additive: a consumer testing
# ``verdict == "confirmed"`` no longer matches a caveated claim, and the CLI
# has exit code 3. That is the point — a CI gate reads neither verdict prose
# nor JSON details, so a repo-supplied sanitizer has to be visible in the
# verdict value itself.
#
# A NEW CAVEAT *KIND* DOES NOT BUMP THIS (e.g. ``displaced_shipped_entry``,
# INV-faput; ``untyped_receiver``, INV-fibis). The shape a consumer parses is
# unchanged — a list of objects each carrying AT LEAST ``kind`` / ``entries`` /
# ``detail``, which a consumer already had to tolerate unknown members of, since
# the kinds present depend on the repo analysed and not on the version. A kind
# may carry an extra key beside those three (``untyped_receiver`` carries the
# ``boundary`` it was scoped to, so a merge can re-render its prose); that is
# additive within the object and invisible to a consumer reading the three.
# What DOES change is which claims are caveated at all, and that is a
# BEHAVIOURAL change disclosed in the changelog rather than a schema one. The
# version moves when the ENVELOPE moves.
#
# NOR DOES A NEW KEY INSIDE ``catalog_provenance`` (e.g.
# ``completeness_grants``, INV-tabaf; ``load_bearing_grants``, WI-lavut;
# ``kind_adjudication``, INV-nular). The reasoning is the caveat-kind
# paragraph's: the shape a consumer parses is unchanged, and
# every key is always present whether or not it has anything to report, so
# reading one that a consumer does not know about is the same non-event as
# reading a caveat kind it does not know about. A key that CHANGED the meaning
# of an existing one would be a different matter and would bump.
#
# 2.2 adds the per-verdict ``analysis_fidelity`` map — language -> the pass IDs
# that produced the CALL edges this verdict rests on (WI-lagod). Additive: a 2.1
# consumer ignoring it still reads a correct verdict. It is a version change and
# not a silent field addition because without it a verdict cannot be compared
# across runs at all: two runs over one crate differing ONLY in backend (e.g.
# SCIP vs tree-sitter) would otherwise produce byte-identical verdict blocks,
# and a reader could not tell which analyzer had spoken. A verdict names what
# it could not examine AND at what analysis fidelity.
#
# NOT ``analysis_methods``, which already exists and records how the taint walk
# REASONED (``ddg`` / ``ddg_mixed`` / ``structural``). A ``structural`` verdict
# and a tree-sitter verdict are different facts; widening that key into this one
# would put two concepts under one name.
#
# 2.1 makes a violated verdict's evidence row a SITUATION rather than a
# source->sink pair wherever the pair was not adjudicated (INV-karud), and adds
# ``source_primitives`` / ``sink_primitives`` / ``sink_symbols`` /
# ``collapsed_flow_count`` to every row. NOT purely additive, and like 1.5 that
# is the point: ``evidence_count`` and the ``details`` count now report
# situations, so a 2.0 consumer tracking a row total sees it fall WITHOUT any
# verdict moving and without any (source symbol, source primitive, sink
# primitive, sink symbol) tuple being dropped. The pair count is still
# available: ``details`` carries a
# ``spanning N source->sink pair(s)`` clause and every row carries
# ``collapsed_flow_count``. The witness scalars keep their names and stay
# valid — each is a member of its own set — so a consumer reading
# ``sink_primitive`` reads one of the primitives the row names rather than a
# field that vanished.
# 2.3 adds ``walk_verdicts`` inside ``dataflow_coverage`` — the §3a walk's own
# result for every finding (``confirmed`` / ``escaped`` / ``not_attempted`` /
# ``unavailable``, plus ``mixed`` for a collapsed row whose members disagreed
# and ``unrecorded``). ``refuted`` is a key too but always 0 here: a flow
# the walk refuted is diverted before it becomes a finding and is counted in
# ``refuted_flows``. See ADR-0052.
#
# This is the borderline case the catalog_provenance paragraph above
# describes. By that rule it would NOT bump: the key is always present, always
# zero-filled, and a 2.2 consumer that ignores it still reads a correct
# verdict. It bumps because a key that makes an EXISTING key interpretable is a
# version change: ``flows_removed_by_walk: 0`` reads as "the walk adjudicated
# these flows and found nothing to remove", but it can equally mean the walk
# never got to look (only ``refuted`` can remove a flow). A consumer's correct
# reading of an unchanged key therefore changes, which is what the "changed
# the meaning of an existing one" carve-out is for.
# 2.4 adds the per-verdict ``resource_naming_flows`` count (WI-bulag / arc T9).
# An ADDED key, so a 2.3 consumer keeps reading correctly -- but the flows it
# counts are NO LONGER in ``evidence_count``, which changes the meaning of an
# existing key and is exactly what the carve-out above exists for. A flow whose
# sink can only have been told WHICH resource to act on is disclosed here
# instead of counted as evidence; it remains a TRUE POSITIVE on the correctness
# axis and is excluded on USEFULNESS, structurally and per sink.
# 2.5 adds the per-verdict ``trusted_sink_flows`` count (WI-lukoz), on 2.4's
# reasoning: an added key, and the flows it counts are not in
# ``evidence_count``. ``trust_level: trusted`` on a project sink excludes that
# sink's flows and discloses them here.
# 2.6 adds the per-evidence-row ``sink_carriers`` (INV-hopib): the calls a
# stream-object sink was written through. A stream written ONLY through
# calls that are themselves sinks in the same zone is not a row of its
# own beside them -- ``print(k, file=sys.stderr)`` is one row, not two -- so
# ``evidence_count`` and the ``details`` count can fall with no verdict moving,
# which is the carve-out's "changed the meaning of an existing key".
# 3.0 renames the §3a walk verdicts ``confirmed`` / ``unconfirmed`` to
# ``reached`` / ``refuted`` (WI-bujum), in every evidence row's
# ``walk_verdict`` / ``walk_verdict_values`` and the
# ``dataflow_coverage.walk_verdicts`` keys. NOT additive, the second breaking
# bump after 2.0: "confirmed" meant the claim holds at the verdict level but a
# secret reached a sink at the walk level, one word for opposite facts. A
# consumer comparing ``walk_verdict == "confirmed"`` must read ``"reached"``.
# ``refuted`` matches the existing ``refuted_flows`` key.
# 3.1 adds the per-verdict ``command_line_flows`` count (WI-zidam), on 2.4's
# reasoning: an added key, and the flows it counts -- untrusted_input from the
# program's own command line -- are not in ``evidence_count`` unless the claim
# sets ``include_command_line: true``.
# 3.2 adds ``dataflow_coverage.flows_withheld_by_walk``, the
# ``dataflow_coverage.walk_verdicts.withheld`` key and the per-verdict
# ``withheld_flows`` count (WI-buzup, ADR-0017 §7b), on 2.4's reasoning: added
# keys, and the flows they count are in neither ``evidence_count`` nor
# ``flows_removed_by_walk``. A §3a walk that relied on a definition another
# name may reach no longer removes its flow; the flow is counted here and a
# confirming verdict on its (source label, sink zone) reads ``inconclusive``.
# The top-level ``unmatched_user_rows`` (the user's catalogue rows that
# matched no call) joined at 3.2 WITHOUT a bump, by the catalog_provenance
# rule above: always present, and no existing key read differently.
# 3.3 adds the caveat kind ``unmatched_user_row`` (WI-lagim) and each row's
# ``standing`` and ``declared_in_repository``. The caveat is the bump, on the
# carve-out: a claim over a label or zone that a run-named row of unverifiable
# name declares read ``confirmed`` in 3.2 and reads ``confirmed_with_caveats``
# now, so the meaning of an unqualified ``confirmed`` narrowed. The same
# release mints a ``start_at: callee`` source at its declaration (WI-joliz),
# which can turn such a ``confirmed`` into ``violated``.
# The evidence row's ``source_parameters`` (which source primitives are a
# request handler's own request parameter, WI-surur) joined 3.3 WITHOUT a
# bump, by the same rule: always present, and no existing key reads
# differently.
# 3.4 replaces ``modules`` with ``count`` in each record of
# ``catalog_provenance.withheld_completeness_grants``. A withheld grant comes
# from a file that declares ``provenance: community``, which may be a
# stranger's, and the record is reported whether or not a row of the file
# matched: the module names are that file's own text. The bump is the
# catalog_provenance paragraph's last sentence: an existing key reads
# differently, since a consumer that listed a withheld grant's modules now
# reads how many there are and opens the file at ``path`` for which.
# ``completeness_grants`` records (grants that applied) keep ``modules``.
VERIFY_CLAIMS_SCHEMA_VERSION = "3.4"

#: The source boundary of argv's untrusted_input half (WI-zidam). A flow from
#: it is set aside and counted in ``command_line_flows`` unless the claim sets
#: ``include_command_line: true``.
COMMAND_LINE_SOURCE_BOUNDARY = "command_line_read"

#: Verdict values that ASSERT THE CLAIM HOLDS. The predicate for "did this
#: claim pass" inside this module (the coverage gate). The CLI's exit code and
#: summary counter in ``commands.verify_claims.cmd_verify_claims`` do not
#: consume it: they compare verdict literals.
#:
#: This exists because a fourth verdict value punches holes in
#: ``!= "confirmed"`` tests scattered across consumers. The honesty gate
#: (:func:`_require_coverage_to_confirm`) is the one that matters: testing
#: ``!= "confirmed"`` there would let a blind analysis return
#: ``confirmed_with_caveats`` instead of ``inconclusive``, reopening the
#: false-confirm class (INV-bitig / INV-javam).
#: ``test_blindness_still_dominates_a_caveated_verdict`` pins that direction.
CONFIRMING_VERDICTS: frozenset[str] = frozenset({
    "confirmed",
    "confirmed_with_caveats",
})

# The process exit codes of ``hypergumbo verify-claims`` (history: WI-tajup).
# Defined here, beside the verdict vocabulary they encode, so the CLI, its
# help text and its tests read one table. No two outcomes share a code: a CI gate reads ``$?``, not stdout.
#
# ``2`` IS INPUT THE COMMAND COULD NOT USE, and no verdict maps to it, so a
# gate can tell a typo in the claims file from a regression (1) and from an
# analysis that could not decide (4).
#
# ``3`` IS ``confirmed_with_caveats`` (INV-pojib): every claim held, at least
# one on something the reader has to see. A gate that accepts 3 accepts
# caveated verdicts and nothing else.
#
# ``4`` IS ``inconclusive``: the analysis could not check a claim. It is not a
# pass.
EXIT_CONFIRMED = 0
EXIT_VIOLATED = 1
EXIT_BAD_INPUT = 2
EXIT_CONFIRMED_WITH_CAVEATS = 3
EXIT_INCONCLUSIVE = 4

#: Verdict -> exit code, in precedence order: the first verdict present in a
#: run decides its code, and a run with none of them exits
#: :data:`EXIT_CONFIRMED`. ``violated`` first; then ``inconclusive`` ahead of
#: ``confirmed_with_caveats`` ("could not look" is worse than "looked, with a
#: named caveat").
VERDICT_EXIT_PRECEDENCE: tuple[tuple[str, int], ...] = (
    ("violated", EXIT_VIOLATED),
    ("inconclusive", EXIT_INCONCLUSIVE),
    ("confirmed_with_caveats", EXIT_CONFIRMED_WITH_CAVEATS),
)


def exit_code_for_verdicts(verdicts: Iterable[ClaimVerdict]) -> int:
    """The exit code a run with these verdicts ends with (see
    :data:`VERDICT_EXIT_PRECEDENCE`)."""
    present = {v.verdict for v in verdicts}
    for verdict, code in VERDICT_EXIT_PRECEDENCE:
        if verdict in present:
            return code
    return EXIT_CONFIRMED

#: Caveat kind: a sanitizer the ANALYSED REPOSITORY supplied is credited with
#: removing a flow that would otherwise have been reported. The tool cannot
#: check that assertion — it takes the repository's word that the named
#: function neutralises the taint — so the verdict rests on an input rather
#: than on the analysis.
#:
#: SCOPE: the SANITIZER channel only (plus credited user function summaries).
#: A user source or sink that REPLACES a shipped one through
#: ``_merge_with_user_override`` leaves no finding to attribute, so it is
#: disclosed by :data:`CAVEAT_DISPLACED_SHIPPED_ENTRY` instead.
CAVEAT_USER_SUPPLIED_SANITIZER = "user_supplied_sanitizer"

#: Caveat kind: the claim held everywhere the analysis could see, and control
#: leaves the process at one or more NAMED call sites whose launched program is
#: not in the edge set. This is ADR-0016 §4's specified consumer of the fourth
#: verdict — "consistent, but opaque boundaries exist that could not be
#: verified".
#:
#: WHY THIS IS NOT ``inconclusive``. That verdict would conflate two states: "a
#: whole language here has no catalogue, I am blind" and "I examined every call
#: and understood them all; three hand control to git/pip/rustup and no static
#: tool can see inside a launched process". The auditor distinction is exact — a
#: DISCLAIMER versus a QUALIFIED OPINION — and because hypergumbo launches
#: programs BY DESIGN, ``confirmed`` would otherwise be permanently unreachable
#: for its own self-proof.
#:
#: THE DIRECTION IS TOWARDS CONFIRMING, so its soundness rests entirely on the
#: launch list being COMPLETE: constructors counted (INV-motos), opacity gated
#: (INV-gahuz), producer stamps unerasable (INV-larol, INV-virat), row-order
#: masking closed (INV-zumin). Raised ONLY when launches are the sole remaining
#: blocker (:attr:`BoundaryCoverage.qualifying_only`).
#:
#: THE WORDING SAYS "could not see INSIDE these launched programs" rather than
#: anything implying full coverage, because "I saw every call" is not "I saw
#: every I/O" — bash redirection writes, for one, emit no edge at all
#: (INV-vavup).
#:
#: SECOND KIND OF SITE, SAME CAVEAT (INV-dudal). A call that is EXACTLY a
#: shipped non-I/O taint sink (ADR-0060: ``eval``, ``window.eval``,
#: ``document.write``, ``document.writeln``) in a module no grant enumerates is
#: an opaque site too: the call is examined, and what the evaluated code or the
#: written markup goes on to do -- a ``fetch``, an ``<img src>`` request -- is
#: in no edge. Rather than counting as a module "the I/O catalog could not
#: classify" (which would withhold every clean verdict), it qualifies one under
#: the same sole-blocker rule as a launch. The detail sentence names each kind.
CAVEAT_OPAQUE_BOUNDARY = "opaque_boundary"

#: Caveat kind: a catalogue entry the tool ships was REPLACED by one the
#: analysed repository supplied, and the replaced entry is exactly the kind of
#: entry that could have produced evidence for THIS claim.
#:
#: INV-faput. User sources/sinks merge via ``_merge_with_user_override``, where
#: a matching (module, name, kind) does not ADD to the catalogue — it FILTERS
#: OUT the shipped row. Example: a repo whose only statement is
#: ``os.remove(os.environ["API_KEY"])``, against "host secrets must not reach
#: the host filesystem", is ``violated`` — but a user file re-declaring
#: ``os.remove`` into a ``dev_zone`` turns it into a ``confirmed`` with no
#: finding left to caveat. Both routes do this: the ``--taint-sinks`` flag and
#: the in-tree ``extra_catalogs:`` block, which needs no flag from whoever runs
#: the tool.
#:
#: STRICTLY STRONGER THAN THE OTHER TWO USER-CATALOGUE CHANNELS. An overlay
#: GRANTS coverage. A user
#: sanitizer DELETES a finding already made, and is attributed on the flow. An
#: override PREVENTS THE FINDING FROM EXISTING — the only one of the three that
#: can leave no trace on any per-flow record, because the sink is gone from the
#: catalogue before propagation runs. INV-pojib's finding-level attribution
#: structurally cannot see it: there is no finding to attribute, nothing is
#: sanitized, and ``caveats`` is *correctly* empty.
#:
#: RAISED ONLY WHERE IT DISCRIMINATES, the same rule the sanitizer caveat
#: follows. A displaced sink whose shipped zone is not this claim's prohibited
#: zone could not have produced evidence for this claim, and reporting it would
#: be noise on every run of a repo that customises its catalogue at all. And a
#: user row moving a sink INTO the prohibited zone ADDS findings — it needs no
#: caveat, which is why the test is zone equality and not "a user row exists".
#:
#: THE RUN-LEVEL DISCLOSURE IS NOT ENOUGH: ``catalog_provenance`` names the
#: file and sets ``user_supplied: true``, so the run says "a user catalogue was
#: used". It does not say "and it removed the sink that would have caught this
#: claim", and without this caveat the VERDICT — the machine surface a consumer
#: branches on — would be byte-identical to an honest confirm.
CAVEAT_DISPLACED_SHIPPED_ENTRY = "displaced_shipped_entry"

#: Caveat kind: the claim held, and a source row for its label or a sink row
#: for its zone, in a catalogue file a flag or the claims file named for this
#: run, matched no call, and its name could not be verified (WI-lagim).
#:
#: The fixture is one letter. A source row naming ``app.handler`` as an entry
#: point gives ``violated``; the same row spelled ``app.handlr`` mints no
#: taint, no flow is built, and without this caveat the claim reads a bare
#: ``confirmed`` at exit 0. The tool cannot tell a misspelling from a function
#: the repository does not use, so it does not withhold the verdict; it names
#: the row in the verdict value a gate reads.
#:
#: RAISED ONLY WHERE THE NAME CANNOT BE VERIFIED (:func:`unmatched_row_standing`,
#: owner ruling). A row whose function is declared in the analysed code and
#: simply never called has its name right, and for a forbidden sink "nothing
#: calls it" is the claim holding. A row called only on receivers of unknown
#: type is already named by :data:`CAVEAT_UNKNOWN_RECEIVER_SCOPE` on the same
#: verdict. A row in the user's own ``taint_*.d/`` is written for every
#: repository they analyse, most of which lack most of its libraries. An
#: unmatched SANITIZER removed no flow. None of those qualifies; all are
#: listed in the run's note and JSON with their standing.
#:
#: SCOPED BY CLAIM, as :data:`CAVEAT_DISPLACED_SHIPPED_ENTRY` is: only a source
#: row declaring the claim's label or a sink row declaring its zone could have
#: produced evidence for it.
CAVEAT_UNMATCHED_USER_ROW = "unmatched_user_row"

#: Caveat kind: the claim held everywhere the analysis could see, and one or
#: more NAMED call sites reach a method the catalogue declares for THIS
#: boundary through a receiver whose type the analysis could not determine.
#:
#: INV-fibis. The two-arm case, stdlib only, no overlay and no opaque launch::
#:
#:     def send_unannotated(sock, payload):          # ARM 1
#:         return sock.sendall(payload)
#:     def send_annotated(sock: socket.socket, ...): # ARM 2
#:         return sock.sendall(payload)
#:
#: ARM 2 reports ``violated``. Without this caveat ARM 1 reads a bare
#: **confirmed** — "This service never sends data over the network" — about a
#: function whose entire body is a network send.
#:
#: WHY THIS IS NOT A COVERAGE FAILURE. ``_adjudicate_external_modules``
#: counts only a dst that NAMES a module; ARM 1's edge is the bare placeholder
#: ``python:external:0-0:sendall:external_symbol``, which names none. That skip
#: is deliberate — the placeholder is the largest edge population in a Python
#: repo and identifies no library to report, so counting it as an uncatalogued
#: module would downgrade nearly every repo to ``inconclusive`` while telling
#: the reader nothing. ``compute_boundary_coverage`` returns ``complete=True``
#: here.
#:
#: SO THE QUALIFICATION IS AT THE VERDICT, ON THE SIBLING ARGUMENT ONE STEP OVER.
#: :data:`CAVEAT_OPAQUE_BOUNDARY`'s own note draws the auditor distinction — a
#: DISCLAIMER ("a whole language here has no catalogue, I am blind") versus a
#: QUALIFIED OPINION ("I examined every call and understood them all; three
#: hand control to git and no static tool can see inside"). "I saw this call, I
#: know ``sendall`` is a catalogued ``net_send`` method, and I could not
#: determine the receiver's type" is a qualified opinion by the same test.
#:
#: BOUNDARY-SCOPED, AND THAT IS WHAT MAKES IT USABLE. A DOWNGRADE on this
#: signal is not: on an ordinary Python repository every boundary would
#: downgrade, because the catalogued method names include ``close`` / ``get`` / ``read`` /
#: ``write`` / ``send`` — the most common method names in Python. So the
#: verdict is QUALIFIED rather than WITHHELD, and a name is matched only
#: against primitives catalogued for the CLAIMED boundary, so an unrelated dict
#: ``.get`` cannot touch a ``net_send`` verdict at all.
#:
#: METHOD-KIND ONLY. A bare ``open()`` has no receiver, so "I could not type the
#: receiver" is not a true sentence about it; matching function-kind rows would
#: make the disclosure false on its own evidence.
#:
#: WHAT IT DOES NOT DO: make the flow VISIBLE. Typing the receiver
#: interprocedurally is the sound recall fix and is separate work (INV-linub
#: L3). This makes the VERDICT honest; it does not make the analysis see
#: further.
CAVEAT_UNTYPED_RECEIVER = "untyped_receiver"

#: The receiver WAS typed -- but from a declared relation-accessor NAME, with
#: nothing known about the root (``resolution_quality="accessor_name"``, stamped
#: by ``hypergumbo_lang_mainstream.py._orm_resolution_quality``).
#:
#: WHY THIS EXISTS AND WHY IT IS NOT THE SIBLING ABOVE. Typing such a receiver
#: REMOVES the site from :func:`untyped_receiver_sites`, so a clean verdict that
#: would otherwise disclose "I could not type N receivers" would fall silent about
#: exactly the calls whose typing rests on a name rather than on a resolved
#: class. That is the false-all-clear direction -- a gate may be tightened on
#: silence, never opened on it -- and the recall gain is not a reason to take
#: the disclosure away with it. So the qualification is not dropped, it is made
#: MORE precise: "typed from a declared accessor name, not from a typed root".
#:
#: WHY A CAVEAT RATHER THAN A REFUSAL. Against size- and frequency-matched
#: WRONG accessor sets, the rule fires far more often on the declared accessors
#: than on the shuffled ones, so the name-keying is overwhelmingly right and
#: refusing it would cost many correctly-slotted edges for a rare error. Being
#: right is not the same as being VERIFIED, and this says which one the reader
#: is getting.
CAVEAT_ACCESSOR_NAME_RECEIVER = "accessor_name_receiver"

#: A clean boundary verdict is CLOSED-WORLD over the receivers the analysis could
#: type, and this says so with a count and a denominator (INV-fibis, unscoped half).
#:
#: WHY ``CAVEAT_UNTYPED_RECEIVER`` DOES NOT COVER THIS. That caveat matches the
#: called method's NAME against primitives catalogued for the claimed boundary
#: — and a name lookup is exactly what an untyped receiver makes meaningless.
#: Real code calls genuine I/O verbs outside the catalogued method-kind names
#: through untyped receivers (``post``, ``upload_file``, ``upload``,
#: ``put_item``/``get_item``, ``download_file``, ``execute_command``), and the
#: boundary-scoped caveat cannot fire on any of them. Such scopes are otherwise
#: protected only by a COVERAGE GAP (uncatalogued module, opaque launch,
#: unsupported language) — every one of which the project intends to close, so
#: that protection SHRINKS as the tool improves. For example, an
#: ``s3_client.upload_file(...)`` on an unannotated parameter, under a project
#: overlay that audits ``boto3`` but omits ``upload_file``, would otherwise read
#: "never sends data over the network: confirmed".
#:
#: WHY THIS QUALIFIES RATHER THAN WITHHOLDS. Withholding on this signal would
#: make every boundary of every repo ``inconclusive``. This caveat
#: QUALIFIES the verdict: the verdict still reads clean, the exit code moves 0 -> 3, and
#: the sentence carries a COUNT AND A DENOMINATOR so a reader can size the
#: unknown rather than only be told one exists. It is capable of NOT firing —
#: an analysis whose receivers are all typed keeps a bare ``confirmed``, which
#: ``test_all_typed_receivers_stays_bare_confirmed`` pins, because a caveat that
#: is always there is discounted by its reader (see
#: :func:`_sanitizer_attribution`).
#:
#: NOT MERGEABLE, and that is why it is absent from :func:`_merge_caveat`'s
#: re-render branch: its counts are computed ONCE over the whole analysis in
#: :func:`unknown_receiver_scope`, so a second writer with a different slice of
#: the same population cannot exist. The kinds in that branch are the ones a
#: second writer CAN widen.
CAVEAT_UNKNOWN_RECEIVER_SCOPE = "unknown_receiver_scope"

#: Some receivers hold a type that a COMMUNITY library-signature row gives
#: (ADR-0061 ruling 2), and a clean verdict says so.
#:
#: WHY IT EXISTS. A row that types a receiver takes its call sites out of
#: :func:`unknown_receiver_scope`, so the caveat above stops firing for them.
#: From a built-in row or the user's own that is the analysis getting better.
#: From a community row it is a clean verdict resting on a file nobody vouches
#: for: with ``copy.copy: io.StringIO`` in such a file, "writes nothing to the
#: file system" went from ``confirmed`` with caveats (exit 3) to a bare
#: ``confirmed`` (exit 0), though the object copied may be an open file. The
#: row still types the receiver, because typing can add a finding; this keeps
#: the half of the disclosure the row would have removed.
#:
#: UNSCOPED, LIKE THE CAVEAT IT STANDS IN FOR, and on both arms: without the
#: row the same sites raise ``unknown_receiver_scope`` on every clean verdict
#: of the run, so a verdict with the row is never cleaner than one without.
#:
#: WHAT THE SENTENCE CLAIMS. That the receiver's type is one a community file
#: gives, not that the file is what typed it: the edge records the type and
#: not the row. A receiver typed the same way by the code's own constructor
#: is counted too, which is why the sentence names the files and how to vouch
#: for one. It can also NOT fire: with no method call on such a type a clean
#: verdict stays bare.
CAVEAT_COMMUNITY_TYPED_RECEIVER = "community_typed_receiver"

#: A clean verdict rests on a language whose analyzer CANNOT SEE external
#: instance-method calls at all, declared rather than inferred
#: (:mod:`hypergumbo_core.analyzer_disclosure`).
#:
#: WHY ITS SIBLINGS DO NOT COVER THIS, and the distinction is the whole reason
#: it exists. ``CAVEAT_UNTYPED_RECEIVER`` and ``CAVEAT_UNKNOWN_RECEIVER_SCOPE``
#: both disclose an EDGE THE ANALYSIS EMITTED and could not adjudicate. An
#: analyzer that emits NO external instance-method call edge at all (WI-nasuf)
#: leaves both silent by construction, and the verdict would otherwise be a
#: bare ``confirmed`` over every catalogued method-kind sink of that language.
#:
#: THE EDGE SET CANNOT DISTINGUISH THE TWO CASES. "this repository contains no
#: external method calls" and "this analyzer never emits them" produce the same
#: empty set and opposite verdicts, so the fact is DECLARED with a date and a
#: measurement instead of being read off the data.
#:
#: A CAVEAT, NOT A WITHHOLD. Those languages do emit call edges, just not this
#: shape, so "I examined everything I could see, except this whole construct"
#: is the true sentence and is a QUALIFIED OPINION (ADR-0016 §4);
#: ``inconclusive`` would claim the analysis formed no view at all. The verdict
#: still reads clean and the exit code moves 0 -> 3.
#:
#: IT DISAPPEARS ON ITS OWN when an analyzer learns to emit the edges
#: (WI-nasuf): the declaration flips and no invariant changes colour.
CAVEAT_ANALYZER_METHOD_CALL_BLIND = "analyzer_method_call_blind"

#: A clean verdict rests on a language whose analyzer DELIBERATELY declines to
#: model some method names, and the catalogue declares some of those names as
#: I/O sinks (INV-polad).
#:
#: THE SIBLING ABOVE IS ABOUT A WHOLE CONSTRUCT; THIS IS ABOUT NAMED METHODS,
#: and they are kept apart because the remedies differ. A language whose
#: analyzer cannot see external instance-method calls AT ALL needs the edges
#: built (WI-nasuf). rust sees them and drops a listed set by name to stop a
#: name-only resolution binding ``x.load()`` to a project ``JoltDevice::load``,
#: which produces mostly false callers (WI-bakak) — a policy that is CORRECT
#: and stays. Collapsing the two would suggest one fix for two different
#: problems.
#:
#: THE OVERLAP IS DERIVED, NOT LISTED. Names such as ``send`` / ``write`` /
#: ``read`` / ``recv`` / ``spawn`` / ``status`` / ``output`` are both on the
#: denylist and declared method-kind sinks by ``rust.yaml``. The overlap is
#: computed from the shipped catalogue at render time, so adding a row for a
#: denylisted name extends the disclosure with nobody remembering to.
#:
#: WHY NOT JUST EMIT THE CALLS: as ordinary unresolved-external edges they
#: substantially inflate both the total edge count and the external
#: population, because the same set holds ``clone`` / ``unwrap`` / ``map``.
#: Declaring the gap says the same true thing for nothing.
CAVEAT_ANALYZER_SUPPRESSED_METHODS = "analyzer_suppressed_methods"

#: A clean verdict rests on a language whose catalogue declares rows that
#: source reaches by a construct which is NOT A CALL, so its analyzer emits no
#: edge for them at all (WI-zumoz).
#:
#: THE THIRD SHAPE. Its two siblings above are a whole call construct the
#: analyzer cannot see, and named methods it declines to resolve. This one is
#: ``ws.onmessage = handler``: a property ASSIGNMENT that registers a receive
#: callback, matched by nothing because nothing is called. The rows —
#: ``WebSocket.onmessage`` / ``onclose``, ``EventSource.onmessage``, the
#: browser WebSocket / SSE receive surface short of ``addEventListener`` —
#: are correct and stay; the remedy is a registration edge, which is recall
#: work, so the gap is declared
#: (``analyzer_disclosure.CONSTRUCT_BLIND_ROWS``) and derived against the
#: shipped catalogue at render time.
CAVEAT_ANALYZER_CONSTRUCT_BLIND = "analyzer_construct_blind"

#: INV-muhij remedy (3). Every sink call in the finding precedes its source, so the
#: walk had no route to demonstrate and the row is not evidence of one. The row is
#: still REPORTED -- this is verdict-neutrality, not removal -- but it does not by
#: itself hold a claim at ``violated``.
#:
#: WHY IT IS NOT SIMPLY DROPPED. A loop makes a textually-earlier sink genuinely
#: reachable from a later source, so the marker means "the walk could not run", not
#: "the flow is impossible". Rows of this shape are predominantly false positives,
#: and a loop enclosing both calls is the exception -- but the walk cannot check
#: enclosure per row (the decision is line-based and the DDG exposes no loop spans
#: there), so the rule is broader than ideal and says so.
CAVEAT_SINK_BEFORE_SOURCE_ONLY = "sink_before_source_only"

#: A higher-fidelity analyzer for a language in this repository is INSTALLED on
#: this machine and was not used (WI-lagod).
#:
#: THE REQUIREMENT THIS ANSWERS: without it, a rust repository analysed with
#: rust-analyzer installed but NOT enabled produces a verdict
#: indistinguishable from one on a machine where no such backend exists, and a
#: reader would act differently on those two. ``analysis_fidelity`` says what
#: RAN; this says what COULD HAVE. They are separate because the first is a
#: statement about the run and the second about the machine, and only the
#: second can be acted on by turning something on.
#:
#: SCOPED TO UNUSED, NOT TO EXISTENCE. When the backend actually ran, its pass
#: ID appears in ``analysis_fidelity`` and this caveat does not fire — if it
#: fired either way, enabling the backend would leave the verdict looking just
#: as qualified and nobody would enable it.
CAVEAT_HIGHER_FIDELITY_AVAILABLE = "higher_fidelity_available"

#: The terminal segments of the catalogue source names whose value the far side
#: merely CHOSE FROM A CONSTRAINED SET rather than authored (WI-jivih, arc T8).
#:
#: Two families: ``accept``'s peer address in seven languages and erlang's
#: ``inet`` DNS answers. The exit status collected by ``os.wait*`` /
#: ``Child.wait`` is not listed: an exit status is not the child's message, so
#: those calls mint no source (WI-lanos, ADR-0049 §Ruling 4), and an entry for
#: a name no source carries would only match an unrelated ``wait``. Matching is
#: on the LAST
#: SEGMENT because the catalogue spells one concept with a different module
#: prefix per language (``gen_tcp.accept``, ``sys/socket.accept``,
#: ``net.Listener.Accept``).
#:
#: DECLARED HERE RATHER THAN COPIED INTO AN INSTRUMENT, so the disclosure and
#: any future measurement read the same list.
#:
#: The shape was defined on ``untrusted_input`` (the far side chose the value),
#: so the caveat also requires that label: a name is matched label-blind, and a
#: row that re-labels away from ``net_recv`` must not keep the caveat. erlang's
#: ``gethostname`` / ``getservbyname`` / ``getservbyport`` read local tables
#: (``host_info_read``, WI-dozul) and are not listed (WI-zakil).
CHOICE_SHAPED_SOURCE_NAMES: frozenset[str] = frozenset({
    # a peer address / connection the far side did not author
    "accept", "transport_accept", "Accept",
    # erlang inet DNS: an address or a name chosen from what exists
    "getaddr", "getaddrs", "gethostbyname", "gethostbyaddr",
})

#: The one taint label the choice shape describes (WI-zakil).
CHOICE_SHAPED_SOURCE_LABEL = "untrusted_input"

#: A reported finding is rooted at a source whose value the far side CHOSE from
#: a constrained set, and hypergumbo does not model that distinction
#: (WI-jivih, arc T8 — a DECLARED BLINDNESS, not a gap nobody noticed).
#:
#: WHY IT IS DECLARED RATHER THAN FIXED, and the number is the reason. Under a
#: 5% finding-weighted share, the source half is not worth a per-row
#: ``value_shape`` field, and the share of findings rooted at such sources is
#: an order of magnitude under that line, while the analysis plainly SEES the
#: population: the rows are found, resolved and walked, and reaching one
#: almost never produces a finding. The emitted caveat detail carries the
#: measurement and its date.
#:
#: WHY IT RIDES THE **VIOLATED** PATH. Most caveats qualify a CLEAN verdict,
#: where the risk is a false all-clear; this one (like the three
#: withheld-community kinds below) qualifies a REPORTED finding, because that
#: is where this blindness costs the reader something: a finding rooted at a choice-shaped source can only
#: ever be a SELECTION finding, never an injected payload, and a claim whose
#: question is injection is reading a stronger fact than the label states.
CAVEAT_CHOICE_SHAPED_SOURCE = "choice_shaped_source"

#: Caveat kind: the claim's sink zone has shapes the analysis cannot reach in a
#: language present in the repo, so a clean verdict holds only for the sinks it
#: could see (INV-pivam). The zones are ADR-0060's non-boundary ones; the shapes
#: are the ``unreached:`` entries of their shipped files (``new Function(s)``,
#: a string ``setTimeout``, an ``innerHTML`` assignment). Without it, a JS
#: ``new Function(process.env.X)()`` against "host_secret must not reach
#: code_execution" would read a bare ``confirmed``.
CAVEAT_UNREACHED_SINK_SHAPES = "unreached_sink_shapes"

#: Caveat kind: a reported flow crosses a sanitizer from a COMMUNITY catalogue
#: file, which was not credited (ADR-0061 ruling 2, WI-dikit). A community row
#: may add a finding but never remove one, and a sanitizer only removes, so the
#: flow is reported -- and the verdict names the withheld sanitizers, because
#: the finding rests on withholding them and the operator can vouch for one
#: (copy its file into taint_sanitizers.d and delete the provenance line).
#: Rides the VIOLATED path, like the choice-shaped caveat: it qualifies a
#: reported finding, not a clean verdict.
CAVEAT_WITHHELD_COMMUNITY_SANITIZER = "withheld_community_sanitizer"

#: Caveat kind: this run's call graph calls function summaries from a
#: COMMUNITY file that would TERMINATE a taint branch, and the walk did not let
#: them (ADR-0061 ruling 2, WI-tigud). Terminating removes a finding, which an
#: unvouched row may not do, so a flow they would have closed may be among the
#: reported ones. RUN-SCOPED like the user-summary credit -- a withheld
#: termination changes which branches the walk follows, not one finding -- so
#: it rides every violated taint verdict of the run and may over-name.
CAVEAT_WITHHELD_COMMUNITY_SUMMARY = "withheld_community_summary"

#: Caveat kind: a reported flow reaches a sink from a COMMUNITY file that
#: declares it ``trust_level: trusted``, and the trust was not credited
#: (ADR-0061 ruling 2, WI-savoh). Trust only takes flows out of the evidence,
#: the half an unvouched row may not do, so the flow is reported and the
#: verdict names the sink. Rides the VIOLATED path, like the withheld
#: sanitizer.
CAVEAT_WITHHELD_COMMUNITY_TRUST = "withheld_community_trust"


@dataclass(frozen=True)
class SinkZoneGap:
    """What one taint claim's sink zone cannot see, per language (INV-pivam).

    Built by ``cmd_verify_claims`` for claims over any built-in zone (the
    I/O-derived ones and ADR-0060's, WI-sojok), over the languages present in
    the repo that a flow of the claim can be in.

    ``uncovered_languages``: present languages with NO sink in the zone, so a
    flow into it there cannot be found at all -- the verdict is withheld, as
    it is for a language with no taint catalogue (INV-potu), one zone at a
    time. ``unreached_shapes``: for present languages that do have sinks in
    the zone, the shapes of it no call edge reaches -- a clean verdict is
    qualified with :data:`CAVEAT_UNREACHED_SINK_SHAPES` naming them.
    ``community_only_languages``: present languages whose every sink in the
    zone is a COMMUNITY row (WI-mizog). Those rows still find flows, but under
    ADR-0061 ruling 2 they "may add findings, but never make a verdict
    cleaner", and counting them as the zone's coverage would be exactly that: a
    claim withheld without them would read ``confirmed`` with them. Withheld like an
    uncovered language, and named apart so the reason is true.
    """

    zone: str
    uncovered_languages: tuple[str, ...]
    unreached_shapes: tuple[tuple[str, tuple[str, ...]], ...]
    community_only_languages: tuple[str, ...] = ()


def _apply_sink_zone_gap(verdict: ClaimVerdict, gap: SinkZoneGap) -> ClaimVerdict:
    """Withhold or qualify a clean verdict by what its sink zone cannot see.

    A ``violated`` or ``inconclusive`` verdict is untouched: a found flow is
    trustworthy whatever else the zone misses, and a withheld verdict is
    already the stronger statement. A language with no sink in the zone
    dominates an unreached shape, for the reason blindness dominates a caveat
    in :func:`_require_coverage_to_confirm`.
    """
    if verdict.verdict not in CONFIRMING_VERDICTS:
        return verdict
    if gap.uncovered_languages or gap.community_only_languages:
        reasons = []
        if gap.uncovered_languages:
            langs = ", ".join(gap.uncovered_languages)
            reasons.append(
                f"language(s) {langs} ha{'s' if len(gap.uncovered_languages) == 1 else 've'} "
                f"no sink in the '{gap.zone}' zone, so a flow into it there could "
                f"not be seen"
            )
        if gap.community_only_languages:
            langs = ", ".join(gap.community_only_languages)
            reasons.append(
                f"language(s) {langs} ha{'s' if len(gap.community_only_languages) == 1 else 've'} "
                f"only community rows in the '{gap.zone}' zone, which may add "
                f"findings but never make a verdict cleaner"
            )
        return _require_coverage_to_confirm(verdict, "; ".join(reasons))
    if not gap.unreached_shapes:
        return verdict
    entries = sorted(
        f"{lang}: {shape}" for lang, shapes in gap.unreached_shapes for shape in shapes
    )
    return replace(
        verdict,
        verdict="confirmed_with_caveats",
        caveats=_merge_caveat(verdict.caveats, {
            "kind": CAVEAT_UNREACHED_SINK_SHAPES,
            "zone": gap.zone,
            "entries": entries,
            "detail": (
                f"No flow reaches a '{gap.zone}' sink the analysis can see. "
                f"These shapes belong to the zone but no call edge reaches "
                f"them, so a flow through one would not be found: "
                f"{'; '.join(entries)}."
            ),
        }),
    )


def _withhold_for_unfollowed_escapes(
    verdict: ClaimVerdict,
    label: str,
    escapes: Sequence[Any],
    include_non_production: bool,
) -> ClaimVerdict:
    """Withhold a clean taint verdict whose label's value was lost (INV-nohob).

    ``escapes`` are :class:`taint.UnfollowedEscape` records: a source of
    ``label`` the walk saw reach a construct neither it nor the call graph
    follows (a callee writing through a pointer parameter, a copy into memory
    the function does not own, a function-like macro, a variadic tail). No
    finding came of it, and that absence is ignorance, so a clean verdict is
    withheld rather than qualified -- torsocks' getenv'd SOCKS5 password
    reaches the network through exactly such a path, and a qualified
    ``confirmed_with_caveats`` would misstate it. Scoped like flows: a non-production source
    counts only under ``include_non_production``. ``violated`` and
    ``inconclusive`` are untouched.
    """
    if verdict.verdict not in CONFIRMING_VERDICTS:
        return verdict
    lost = sorted({
        f"{e.construct} at {_symbol_path_slot(e.source_symbol)}:{e.site_line} "
        f"({e.source}"
        + (f", if a name the walk does not follow holds `{e.alias}`" if e.alias else "")
        + ")"
        for e in escapes
        if e.taint_label == label and (
            include_non_production
            or symbol_source_scope(e.source_symbol) == SOURCE_SCOPE_PRODUCTION
        )
    })
    if not lost:
        return verdict
    return _require_coverage_to_confirm(verdict, (
        f"{label} data leaves through {len(lost)} construct(s) the taint walk "
        f"does not follow ({_render_capped_names(lost)}), so where it goes "
        f"was never examined"
    ))



#: How each exposure kind reads in a withheld verdict's ``details``
#: (``cfg.EXPOSURES``).
_EXPOSURE_WORDING = {
    "in_place_store": "stored into",
    "self_reference": "rebuilt from itself in",
    "address_taken": "held by address-taken",
    "captured": "held by closure-captured",
}


def _withhold_for_unmodeled_alias(
    verdict: ClaimVerdict,
    label: str,
    zone: str,
    flows: Sequence[Any],
    include_non_production: bool,
) -> ClaimVerdict:
    """Withhold a clean taint verdict the §3a walk could not earn (WI-buzup).

    ``flows`` are :class:`taint.WithheldFlow` records: the walk exhausted every
    route it could follow from a source of ``label`` to a sink in ``zone``, but
    relied on a definition another name may reach (ADR-0017 §7b) -- so the
    flow was neither removed nor reported. A claim on that (label, zone) may
    not read clean on that walk's word: a confirming verdict becomes
    ``inconclusive``. Scoped by SINK ZONE as well as label, unlike
    :func:`_withhold_for_unfollowed_escapes`, because here the walk knows the
    sink. Non-production sources count only under ``include_non_production``,
    as flows do. Every verdict records the count (``withheld_flows``); only a
    confirming one changes.
    """
    matching = [
        f for f in flows
        if f.taint_label == label and f.sink_zone == zone and (
            include_non_production
            or symbol_source_scope(f.source_symbol) == SOURCE_SCOPE_PRODUCTION
        )
    ]
    if not matching:
        return verdict
    verdict = replace(verdict, withheld_flows=len(matching))
    if verdict.verdict not in CONFIRMING_VERDICTS:
        return verdict
    sites = sorted({
        f"{label} from {f.source} {_EXPOSURE_WORDING.get(f.site.exposure, f.site.exposure)}"
        f" `{f.site.variable}` at {_symbol_path_slot(f.function)}:{f.site.line}"
        + (f", so {symbol_name_slot(f.function)} returns it only if "
           f"another name holds it" if f.returned else "")
        for f in matching
    })
    return _require_coverage_to_confirm(verdict, (
        f"the taint walk found no route to {zone} it could follow for "
        f"{len(matching)} flow(s), but each relied on a value another name may "
        f"reach ({_render_capped_names(sites)}), and the walk does not follow "
        f"aliases, so it was not established that the value never reaches {zone}"
    ))


#: The boundary a request handler's ingress belongs to, and so the scope the
#: unseeded-ingress withhold applies to: a ``net_recv`` boundary claim and a
#: taint claim on the label ``net_recv`` derives (``untrusted_input``).
REQUEST_INGRESS_BOUNDARY = "net_recv"


def ingress_candidates(behavior_map: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The request-handler list the unseeded-ingress disclosure reads (WI-vumig).

    A current map carries ``request_ingress``: every request-handler
    candidate BEFORE ``detect_entrypoints`` applies its rank floor and its
    size cap. ``entrypoints`` is a ranked OVERVIEW, floored at
    ``MIN_ENTRYPOINT_CONFIDENCE`` and capped by repo size with a 40% per-kind
    share, so a completeness statement read off it is silently partial: the
    capped list can omit route handlers. An older map has no such
    key and the capped list is all there is, so that is read: partial, but
    no handler invented. The key's PRESENCE decides -- an empty list is the
    positive statement that the detector found no request handler.
    """
    entries = behavior_map.get("request_ingress")
    if isinstance(entries, list):
        return entries
    return list(behavior_map.get("entrypoints") or [])


def unseeded_ingress_handlers(
    entrypoints: Sequence[Mapping[str, Any]],
    *,
    include_non_production: bool = False,
    represented: Collection[str] = (),
) -> list[str]:
    """The request handlers no taint source represents (WI-fuzik).

    A web framework hands each route handler its request as a PARAMETER
    (Express ``req.query.p``) or a framework GLOBAL (Flask ``request.args``).
    A catalogue row matched on a call edge seeds the request only through an
    accessor call it names (a servlet's ``req.getParameter``), and
    :func:`taint.parameter_seeds` seeds the request parameter itself only
    where the handler's kind has a framework contract (Express's first
    argument, Go's ``*http.Request``) and the handler uses it (WI-sosov).
    Otherwise the request is never a source (WI-ritog) and what the handler
    does with it is never examined. ADR-0049 ruling 3 licenses such an ingress
    only when its arrival scope is represented as a source OR a disclosure is
    in place; this is the disclosure, read off the graph's own request-handler
    entrypoints (:data:`entrypoints.REQUEST_INGRESS_KINDS`) so it does not
    depend on any catalogue row -- the deferred-crossing shadow does, and a
    framework module declared complete leaves it nothing to fire on.

    The caller hands it :func:`ingress_candidates`: the map's
    ``request_ingress`` (every handler, before the entrypoint floor and cap)
    or, on an older map, the capped ``entrypoints``. Every handler is listed
    except one in ``represented``: the symbol ids
    :func:`taint.represented_ingress_callers` found to be the CALLER of a
    matched ``untrusted_input`` source from a builtin or user-vouched row
    (WI-ritog; ADR-0049 ruling 3 removes a handler only against a represented
    crossing, and ADR-0061 ruling 2 keeps a community row from cleaning),
    plus, in the taint arm's list only, the handlers a parameter seed was
    minted for; the boundary arm's list keeps those in (WI-sosov). A
    narrowing keyed to a seed marker nothing emits would be a consumer of a
    shape nothing produces; this one keys on the walk's own source matches,
    so the list narrows framework by framework as seeds are added (WI-ritog).
    Scoped like flows: a handler in test code counts only
    under ``include_non_production``. Each entry names the handler, its file
    and line and the route, so the disclosure can be checked against source.
    """
    from .entrypoints import REQUEST_INGRESS_KINDS

    handlers: set[str] = set()
    for ep in entrypoints:
        if ep.get("kind") not in REQUEST_INGRESS_KINDS:
            continue
        symbol_id = str(ep.get("symbol_id") or ep.get("node_id") or "")
        if not symbol_id or symbol_id in represented:
            continue
        if (
            not include_non_production
            and symbol_source_scope(symbol_id) != SOURCE_SCOPE_PRODUCTION
        ):
            continue
        parts = symbol_id.rsplit(":", 3)
        line = parts[1].split("-", 1)[0] if len(parts) == 4 else "?"
        label = ep.get("label")
        handlers.add(
            f"{symbol_name_slot(symbol_id)} at {symbol_path_slot(symbol_id)}:{line}"
            + (f" ({label})" if label else "")
        )
    return sorted(handlers)


def _withhold_for_unseeded_ingress(
    verdict: ClaimVerdict, scope: str, handlers: Sequence[str],
) -> ClaimVerdict:
    """State the unseeded request ingress on a ``net_recv``-scoped verdict.

    ``scope`` is the claim's taint label or its boundary. On a clean verdict
    the ingress WITHHOLDS (``inconclusive``), as an unfollowed escape does
    (INV-nohob): the absence of a finding is ignorance, not evidence. Without
    it, one overlay entry declaring ``flask`` complete would turn "untrusted
    input never chooses a file to write" into ``confirmed_with_caveats`` over
    ``open(request.args.get("p"), "w")`` (WI-fuzik).
    On a verdict ALREADY withheld for another reason it is appended, so the
    real gap is stated whether or not an unrelated reason happens to hold the
    verdict. ``violated`` is untouched: a finding stands on its own.
    """
    from .taint import AUTO_SOURCE_LABEL_MAP

    if not handlers or scope not in (
        REQUEST_INGRESS_BOUNDARY, AUTO_SOURCE_LABEL_MAP.get(REQUEST_INGRESS_BOUNDARY),
    ):
        return verdict
    if scope == REQUEST_INGRESS_BOUNDARY:
        # The boundary arm (WI-sosov): a request that arrives as a parameter
        # or a framework global is a crossing the I/O boundary map records
        # nothing for, whether or not the taint walk follows the value.
        reason = (
            f"{len(handlers)} request handler(s) receive network data that no "
            f"net_recv crossing represents ({_render_capped_names(list(handlers))}): "
            f"the framework hands each its request as a parameter or a framework "
            f"global, which the I/O boundary map records no crossing for, "
            f"so the arrival is disclosed here rather than counted"
        )
    else:
        reason = (
            f"{len(handlers)} request handler(s) receive network data that no "
            f"taint source represents ({_render_capped_names(list(handlers))}): "
            f"the framework hands each its request as a parameter or a framework "
            f"global, which this analysis does not seed as a source, "
            f"so what the handler does with that data was never examined"
        )
    if verdict.verdict in CONFIRMING_VERDICTS:
        return _require_coverage_to_confirm(verdict, reason)
    if verdict.verdict == "inconclusive":
        return replace(verdict, details=f"{verdict.details} ALSO: {reason}.")
    return verdict

def is_choice_shaped_source(primitive: str) -> bool:
    """Whether a source primitive's value was CHOSEN rather than authored.

    Resolves on the terminal segment of the qualified name; see
    :data:`CHOICE_SHAPED_SOURCE_NAMES` for why.
    """
    if not primitive:
        return False
    return primitive.rsplit(".", 1)[-1] in CHOICE_SHAPED_SOURCE_NAMES


#: Backend name (as a person types it at ``--backend``) -> the pass ID its
#: edges actually carry. Without this the "did it run?" check compares a
#: human-facing label against a producer stamp and answers no every time, so a
#: run WITH the backend on would still be told to turn it on.
_BACKEND_PASS_IDS: dict[str, str] = {"rust-analyzer": "scip"}


def _merge_caveat(
    existing: list[dict[str, Any]], new: dict[str, Any],
) -> list[dict[str, Any]]:
    """Add a caveat, or fold it into the entry that already carries its kind.

    WHY FOLD RATHER THAN APPEND. Caveats are appended, not assigned, so a
    second writer cannot erase the first (INV-virat's class); an unguarded
    append would let the SAME kind accumulate. A claims file holding both a
    boundary claim and a taint claim would give the boundary verdict
    ``['opaque_boundary', 'opaque_boundary']``, because ``verify_claim``
    attaches the caveat and :func:`_require_coverage_to_confirm` then appends
    the taint arm's copy to the same verdict.

    Not cosmetic: ``caveats`` is the machine surface a consumer branches on and
    COUNTS, so a doubled entry says a claim rests on twice as many unverifiable
    doors as it does.

    THE UNION IS KEPT, NOT THE FIRST. If two paths ever disagree about which
    sites they saw, under-reporting unverifiable doors is the failure that
    matters; over-reporting is merely noisy. Entries stay sorted so the merged
    list is stable across runs and diffable.
    """
    for i, cav in enumerate(existing):
        if cav.get("kind") != new.get("kind"):
            continue
        # A deferred-crossing caveat is PER BOUNDARY (INV-fogum): one taint
        # label can be derived from two shadowed boundaries (``net_recv`` and
        # ``db_read`` both give ``untrusted_input``), and folding them would
        # keep the first boundary's name over the second's sites.
        if (new.get("kind") == "deferred_crossing"
                and cav.get("boundary") != new.get("boundary")):
            continue
        merged_entries = sorted(
            set(cav.get("entries") or []) | set(new.get("entries") or [])
        )
        if merged_entries == list(cav.get("entries") or []):
            return existing
        rebuilt = dict(cav)
        rebuilt["entries"] = merged_entries
        # Re-render so the prose agrees with the widened entry list rather
        # than quoting a stale count — a disclosure whose sentence and whose
        # data disagree is worse than either alone. Only the kinds whose
        # SENTENCE quotes their entries appear here; the sanitizer and
        # displaced-entry kinds do not, so their merged prose is already true.
        # Any other kind that quotes its entries must be added below or it
        # will silently keep a stale sentence.
        if new.get("kind") == CAVEAT_OPAQUE_BOUNDARY:
            rebuilt = _opaque_boundary_caveat(merged_entries)
        elif new.get("kind") == CAVEAT_UNTYPED_RECEIVER:
            rebuilt = _untyped_receiver_caveat(
                cav.get("boundary", ""), merged_entries,
                arm=cav.get("arm", _ARM_BOUNDARY),
                collisions=(
                    set(cav.get("known_collisions") or ())
                    | set(new.get("known_collisions") or ())
                ),
            )
        elif new.get("kind") == "deferred_crossing":
            rebuilt = _deferred_crossing_caveat(
                cav.get("boundary", ""), merged_entries,
                arm=cav.get("arm", _ARM_BOUNDARY),
            )
        return [*existing[:i], rebuilt, *existing[i + 1:]]
    return [*existing, new]


def _opaque_boundary_caveat(sites: list[str]) -> dict[str, Any]:
    """The one place the opaque-site caveat is built, for both claim kinds.

    Boundary claims and taint claims reach this from different code paths, and
    two spellings of one disclosure would drift the first time either was
    edited (L53). A parity
    test asserts both paths produce the same ``kind`` and the same site list.

    TWO KINDS OF SITE, ONE KIND OF CAVEAT (INV-dudal). A launch hands control to
    a program; a shipped non-I/O sink (``eval``, ``document.write``) hands data
    to the engine as code or markup. Both are examined calls whose continuation
    is invisible, so they share the kind and the entry list; the sentence names
    each for what it is, and a launch-only list gets the launch sentence alone.
    """
    evaluated = _evaluation_site_names()
    evaluations = [s for s in sites if s in evaluated]
    launches = [s for s in sites if s not in evaluated]
    parts: list[str] = []
    if launches:
        parts.append(
            f"Control leaves this process at {len(launches)} call site(s) — "
            f"{', '.join(launches)} — and hypergumbo cannot see inside a "
            f"launched program, so what those programs do is not covered by "
            f"this verdict."
        )
    if evaluations:
        parts.append(
            f"Data is evaluated as code or written into the page as markup at "
            f"{len(evaluations)} call site(s) — {', '.join(evaluations)} — and "
            f"hypergumbo cannot see what that code or markup goes on to do, so "
            f"it is not covered by this verdict."
        )
    return {
        "kind": CAVEAT_OPAQUE_BOUNDARY,
        "entries": list(sites),
        "detail": " ".join(
            ["The claim holds everywhere the analysis could see.", *parts],
        ),
    }


def _opaque_sites_reason(launches: list[str], evaluations: list[str]) -> str:
    """The coverage reason's opening clause for named opaque sites (INV-dudal).

    No trailing conclusion: the caller appends "so whether this I/O happens
    there was never examined", and ``verify_claim`` appends its own. A
    launch-only list renders the launch clause alone.
    """
    parts: list[str] = []
    if launches:
        parts.append(
            f"launches an external program at {len(launches)} call site(s) "
            f"({_render_capped_names(launches)}) and cannot see what the "
            f"launched program does"
        )
    if evaluations:
        parts.append(
            f"evaluates data as code or writes it into the page as markup at "
            f"{len(evaluations)} call site(s) "
            f"({_render_capped_names(evaluations)}) and cannot see what that "
            f"code or markup goes on to do"
        )
    return "the analysis " + "; and it ".join(parts)


#: How many call sites to spell out in the untyped-receiver caveat before the
#: sentence switches to naming the distinct METHODS instead. Same value and same
#: reasoning as :data:`_MAX_REPORTED_UNCATALOGUED_MODULES` — a disclosure is read
#: by a human deciding whether to trust a verdict, and a wall is not read at all.
_MAX_REPORTED_UNTYPED_SITES = 5


#: Which verdict arm an ``untyped_receiver`` caveat was raised for. ONE caveat
#: KIND, TWO ARMS, because the fact is one fact — a catalogued method was called
#: on a receiver whose type the analysis could not determine — and a consumer
#: filtering on ``kind`` wants both. What differs is only WHICH catalogue
#: declares the method and WHAT the reader consequently does not know, so those
#: two clauses are selected here rather than by a second builder. Two spellings
#: of one disclosure drift the first time either is edited (L53).
_ARM_BOUNDARY = "boundary"
_ARM_TAINT = "taint"

#: The noun for the catalogue that declares the method, per arm. A boundary
#: claim is adjudicated against the I/O primitive catalogue; a taint claim
#: against the SINK catalogue, which is a different document with a different
#: vocabulary (zones, not boundaries) and which a repository can extend with
#: ``--taint-sinks``.
_UNTYPED_SCOPE_NOUN = {
    _ARM_BOUNDARY: "catalogue",
    _ARM_TAINT: "sink catalogue",
}

#: What the reader does not know, per arm — the clause that makes the sentence
#: worth reading. The boundary question is whether the call performs the I/O at
#: all; the taint question presupposes that and asks whether tainted data
#: REACHES it, so a taint reader who was told only "we could not decide whether
#: this is I/O" would not learn that the FLOW is what went unbuilt.
_UNTYPED_CONSEQUENCE = {
    _ARM_BOUNDARY: (
        "so whether those calls perform this I/O was never decided"
    ),
    _ARM_TAINT: (
        "so a flow reaching that sink could neither be constructed nor "
        "ruled out"
    ),
}


#: How the deferred-crossing sentence ends, per verdict arm. Under a taint
#: claim no ``net_recv`` RESULT was asked for, so the boundary arm's ending would
#: describe a verdict the reader does not have (INV-fogum).
_DEFERRED_CONSEQUENCE = {
    _ARM_BOUNDARY: "a clean {boundary} result does not cover it.",
    _ARM_TAINT: (
        "no taint flow can start from data arriving there, so a clean taint "
        "verdict over what {boundary} would supply does not cover it."
    ),
}


def _deferred_crossing_caveat(
    boundary: str, sites: list[str], *, arm: str = _ARM_BOUNDARY,
) -> dict[str, Any]:
    """The one place the deferred-crossing disclosure is built (ADR-0049).

    Same rule as :func:`_opaque_boundary_caveat` and
    :func:`_untyped_receiver_caveat`: two spellings of one disclosure drift the
    first time either is edited.

    THE SENTENCE HAS TO SAY WHY THE CALL IS NOT A NEGATIVE. The catalogue
    classified these calls exactly right — a server launch really is a network
    primitive — and that correctness is precisely what would otherwise make them
    examined negatives. So the wording names the ARRIVAL problem (the data
    reaches a scope this call does not name) rather than suggesting a missing
    row, which would send the reader to add one that already exists. That is the
    same mistake ``_opaque_boundary_caveat`` avoids for launches.

    Boundary in the prose because the caveat is boundary-SCOPED: a reader seeing
    ``ListenAndServe`` under a ``net_recv`` claim needs to know that is why it
    was raised, and that their ``fs_write`` claim was deliberately untouched.
    """
    where = ", ".join(sites[:_MAX_REPORTED_UNTYPED_SITES])
    more = len(sites) - _MAX_REPORTED_UNTYPED_SITES
    if more > 0:
        where = f"{where} (+{more} more)"
    return {
        "kind": "deferred_crossing",
        "arm": arm,
        "boundary": boundary,
        "entries": list(sites),
        "detail": (
            f"{len(sites)} call site(s) ({where}) open a {boundary} channel "
            f"whose data arrives at a point the call does not name — a server "
            f"launch, registration or subscription, or a query composed here "
            f"and evaluated elsewhere. The data reaches a handler or a later "
            f"evaluation, not this call's return value, so this analysis "
            f"cannot examine what arrives; "
            f"{_DEFERRED_CONSEQUENCE[arm].format(boundary=boundary)}"
        ),
    }


def _untyped_receiver_caveat(
    boundary: str, sites: list[str], *, arm: str = _ARM_BOUNDARY,
    collisions: AbstractSet[str] = frozenset(),
) -> dict[str, Any]:
    """The one place the untyped-receiver disclosure is built.

    Same rule as :func:`_opaque_boundary_caveat` and for the same reason: two
    spellings of one disclosure drift the first time either is edited (L53).
    The boundary is in
    the prose because the caveat is boundary-SCOPED — a reader seeing
    ``sendall`` under a ``net_send`` claim needs to know that is why it was
    raised, and that an unrelated ``.get`` was deliberately not.

    THE SENTENCE SAYS WHAT IS UNKNOWN AND WHAT IS NOT. The receiver's TYPE is
    the unknown; the call site is known exactly, which is why the entries are
    checkable locations rather than a count.

    KNOWN COLLISIONS LAST (WI-jiful). ``collisions`` is the subset of ``sites``
    whose method name the catalogue lists in ``ambiguous_names`` -- the
    short-name collision set the row choice itself consults
    (:func:`untyped_receiver_known_collisions`). Such sites -- ``.replace()``,
    mostly ``str.replace``, for one -- can be a large share of the list and
    would bury the ``mkdir`` and ``write_text`` sites a reader can act on. They are still
    DISCLOSED (``pathlib.Path.replace`` is a real sink an untyped receiver could
    be), and ``entries`` keeps every site; they are listed after the others,
    named in a clause of their own, and carried in ``known_collisions`` so a
    merge re-renders the same sentence. With no collision there is no such
    clause and no ``known_collisions`` key.
    """
    marked = sorted(s for s in sites if s in collisions)
    marked_set = set(marked)
    plain = [s for s in sites if s not in marked_set]
    if len(sites) <= _MAX_REPORTED_UNTYPED_SITES:
        where = ", ".join(plain + marked)
    else:
        # AT SCALE THE SITES ARE NOT THE FACT; THE METHOD NAMES ARE. Hundreds
        # of sites can collapse to a handful of distinct names, or to a single
        # one (``get``). A reader deciding whether to trust the verdict acts on
        # "which methods" — ``group`` is almost all ``re.Match``, ``read_text``
        # is almost all ``pathlib`` — and cannot act on five arbitrary line
        # numbers out of hundreds.
        # The full site list is still in ``entries``, which is the machine
        # surface; this only bounds the sentence a human reads, the same trade
        # ``_MAX_REPORTED_UNCATALOGUED_MODULES`` and ``_MAX_EVIDENCE_ROWS``
        # make.
        colliding_names = sorted({_site_method(s) for s in marked})
        names = sorted(
            {_site_method(s) for s in plain} - set(colliding_names),
        ) + colliding_names
        more = len(names) - _MAX_REPORTED_UNTYPED_SITES
        suffix = f" (+{more} more)" if more > 0 else ""
        shown = ", ".join(names[:_MAX_REPORTED_UNTYPED_SITES])
        where = (
            f"{len(names)} distinct method(s): {shown}{suffix}; "
            f"the full site list is in this caveat's `entries`"
        )
    collision_clause = ""
    if marked:
        collision_names = ", ".join(sorted({_site_method(s) for s in marked}))
        collision_clause = (
            f" {len(marked)} of them call a name the catalogue lists as a "
            f"known short-name collision with a common non-I/O method "
            f"({collision_names}); they are listed last."
        )
    caveat: dict[str, Any] = {
        "kind": CAVEAT_UNTYPED_RECEIVER,
        # CARRIED, NOT RE-DERIVED. ``_merge_caveat`` re-renders a widened entry
        # list so the prose cannot quote a stale count, and it can only do that
        # for a caveat that says what it is about. The opaque kind needs no such
        # field because its sentence names no scope.
        "boundary": boundary,
        # CARRIED FOR THE SAME REASON AS ``boundary``: ``_merge_caveat``
        # re-renders a widened entry list, and it can only reproduce the
        # sentence it started from if the caveat says which arm raised it.
        "arm": arm,
        "entries": list(sites),
        "detail": (
            f"The claim holds everywhere the analysis could see. At "
            f"{len(sites)} call site(s) — {where} — a method the {boundary} "
            f"{_UNTYPED_SCOPE_NOUN[arm]} declares is called on a receiver "
            f"whose type could not be determined, "
            f"{_UNTYPED_CONSEQUENCE[arm]}.{collision_clause}"
        ),
    }
    if marked:
        # CARRIED, NOT RE-DERIVED, like ``boundary`` and ``arm``: the merge
        # re-renders from the caveat alone and has no catalogue to ask.
        caveat["known_collisions"] = marked
    return caveat


def _accessor_name_receiver_caveat(
    boundary: str, sites: list[str], scope: tuple[int, int] = (0, 0),
) -> dict[str, Any]:
    """The one place the accessor-name-receiver disclosure is built.

    SAYS WHAT IS KNOWN AND WHAT IS NOT, which is the whole difference from its
    sibling. The receiver's type is not unknown here -- it was inferred, and the
    sentence says from WHAT, because "typed" and "typed from a name" support
    different amounts of trust and a reader deciding whether to act on a clean
    verdict needs the second one spelled out.
    """
    if len(sites) <= _MAX_REPORTED_UNTYPED_SITES:
        where = ", ".join(sites)
    else:
        names = sorted({_site_method(s) for s in sites})
        more = len(names) - _MAX_REPORTED_UNTYPED_SITES
        suffix = f" (+{more} more)" if more > 0 else ""
        shown = ", ".join(names[:_MAX_REPORTED_UNTYPED_SITES])
        where = (
            f"{len(names)} distinct method(s): {shown}{suffix}; "
            f"the full site list is in this caveat's `entries`"
        )
    return {
        "kind": CAVEAT_ACCESSOR_NAME_RECEIVER,
        # CARRIED, NOT RE-DERIVED, for the reason the sibling gives:
        # ``_merge_caveat`` re-renders a widened entry list and can only do so
        # for a caveat that says what it is about.
        "boundary": boundary,
        "entries": list(sites),
        "scope": list(scope),
        "detail": (
            f"The claim holds everywhere the analysis could see. At "
            f"{len(sites)} call site(s) — {where} — a method the {boundary} "
            f"catalogue declares is called on a receiver whose type was "
            f"inferred from a declared relation-accessor NAME rather than from "
            f"a resolved class, so this verdict rests on that inference being "
            f"right about those receivers." + _scope_clause(scope)
        ),
    }


def _scope_clause(scope: tuple[int, int]) -> str:
    """" Across the analysis, N of M ..." — the denominator, or nothing.

    A count without one is unactionable, and a denominator of zero is not a
    ratio; both cases render no clause rather than a misleading fraction.
    """
    typed, total = scope
    if not total or not typed:
        return ""
    return (
        f" Across the whole analysis {typed} of {total} method-call receivers "
        f"were typed this way."
    )


def method_kind_count(catalog: IoBoundaryCatalog) -> tuple[int, int]:
    """``(method-kind primitives, all primitives)`` of one resolved catalogue."""
    prims = catalog.primitives
    return (
        sum(1 for p in prims if reached_through_an_instance(getattr(p, "kind", ""))),
        len(prims),
    )


def _analyzer_method_call_blind_caveat(
    languages: list[str],
    counts: Mapping[str, tuple[int, int]],
) -> dict[str, Any]:
    """The one place the declared-blindness disclosure is built.

    NAMES THE LANGUAGE AND THE SCALE, because "some calls were not seen" is
    unactionable while "<language>: N of M catalogued primitives are
    method-kind" tells a reader whether this verdict is worth anything for
    their repository. The count is the catalogue THIS RUN resolved
    (``counts``, :attr:`BoundaryCoverage.method_kind_counts`), never a fresh
    load: the run's catalogue is the one whose rows were matched, so
    ``--no-default-overlays`` drops the community rows from the count and a
    user overlay adds its own (WI-tobit). A language with no count (none was
    resolved for it) is named without one.
    """
    from .analyzer_disclosure import DECLARATIONS

    parts = []
    for lang in languages:
        if lang not in counts:
            parts.append(lang)
            continue
        methods, total = counts[lang]
        parts.append(f"{lang} ({methods} of {total} catalogued primitives "
                     f"are method-kind)")
    measured = sorted({
        DECLARATIONS[lang].measured for lang in languages
        if lang in DECLARATIONS
    })
    when = f" Declared {'/'.join(measured)}." if measured else ""
    return {
        "kind": CAVEAT_ANALYZER_METHOD_CALL_BLIND,
        "entries": list(languages),
        "detail": (
            f"This verdict rests on {'a language' if len(languages) == 1 else 'languages'} "
            f"whose analyzer emits no call edge for an external "
            f"instance-method call, so calls of that shape were never seen and "
            f"could be neither adjudicated nor disclosed individually: "
            f"{', '.join(parts)}.{when}"
        ),
    }


def _analyzer_suppressed_methods_caveat(
    entries: dict[str, list[str]],
) -> dict[str, Any]:
    """The one place the suppressed-sink-name disclosure is built.

    NAMES THE METHODS, not just the count, because the reader's question is
    "does my code call one of these?" and only the list answers it. A reader
    who sees ``send`` can check their sockets; a reader who sees "9 methods"
    cannot check anything.
    """
    parts = [
        f"{lang} ({', '.join(sorted(names))})"
        for lang, names in sorted(entries.items())
    ]
    return {
        "kind": CAVEAT_ANALYZER_SUPPRESSED_METHODS,
        "entries": sorted(entries),
        "detail": (
            "This verdict is closed-world over the method names the analysis "
            "models. Some methods the I/O catalogue declares as sinks are "
            "deliberately not resolved by name, because without a receiver "
            "type a name-only match binds unrelated calls together — so a "
            "call to one of them on an untypable receiver was neither "
            "adjudicated nor individually disclosed: " + "; ".join(parts) + "."
        ),
    }


def _analyzer_construct_blind_caveat(
    entries: dict[str, list[str]],
) -> dict[str, Any]:
    """The one place the construct-unreachable-row disclosure is built.

    NAMES THE ROWS AND THE CONSTRUCT, because for a row nobody CALLS the
    reader's grep target is the construct (``ws.onmessage =``), not a method
    name, and the date says how stale the declaration may be.
    """
    from .analyzer_disclosure import CONSTRUCT_BLIND_ROWS

    parts = [
        f"{lang} ({', '.join(sorted(rows))}; reached by "
        f"{CONSTRUCT_BLIND_ROWS[lang].construct}; declared "
        f"{CONSTRUCT_BLIND_ROWS[lang].measured})"
        for lang, rows in sorted(entries.items())
    ]
    return {
        "kind": CAVEAT_ANALYZER_CONSTRUCT_BLIND,
        "entries": sorted(entries),
        "detail": (
            "This verdict is closed-world over the constructs the analysis "
            "emits call edges for. Some rows the I/O catalogue declares as "
            "sinks are reached in source by a construct that is not a call, "
            "for which the analyzer emits no edge — so a use of one of them "
            "was neither adjudicated nor individually disclosed: "
            + "; ".join(parts) + "."
        ),
    }


def _unknown_receiver_scope_caveat(
    sites: int, method_calls: int, names: list[str],
) -> dict[str, Any]:
    """The one place the closed-world disclosure is built.

    THE SENTENCE IS ABOUT THE VERDICT'S SCOPE, NOT ABOUT A SITE. Its sibling
    names checkable locations because it knows something about them — the
    catalogue declares that method for this boundary. Here the whole point is
    that nothing is known about them, so what a reader can act on is the SIZE of
    the unknown and WHICH METHODS it covers: 1-of-3 and 1-of-3000 are different
    verdicts, and ``append``/``items`` reads very differently from
    ``upload_file``/``post``. Builtin container/string method names are a
    large share of untyped-receiver sites, which is exactly the calibration a
    bare "some receivers were unknown" would deny the reader.
    """
    more = len(names) - _MAX_REPORTED_UNTYPED_SITES
    suffix = f" (+{more} more)" if more > 0 else ""
    shown = ", ".join(names[:_MAX_REPORTED_UNTYPED_SITES])
    return {
        "kind": CAVEAT_UNKNOWN_RECEIVER_SCOPE,
        # The distinct METHOD NAMES, not the sites: see the docstring. The
        # machine surface and the sentence agree on the same list, so a
        # consumer and a human cannot come to different readings.
        "entries": list(names),
        "sites": sites,
        "method_calls": method_calls,
        "detail": (
            f"This verdict is closed-world over the receivers the analysis "
            f"could type. At {sites} of {method_calls} method call site(s) the "
            f"receiver's type could not be determined, so the catalogue could "
            f"not be asked what those calls do — distinct method(s): "
            f"{shown}{suffix}."
        ),
    }
def _community_typed_receiver_caveat(
    sites: int, method_calls: int, names: list[str], files: list[str],
) -> dict[str, Any]:
    """The one place the community-typed-receiver disclosure is built.

    Names the METHODS (the repository's own words) and the FILES, never a row:
    a community file's text is not printed (WI-hudap), and the file is what a
    reader vouches for or removes.
    """
    more = len(names) - _MAX_REPORTED_UNTYPED_SITES
    suffix = f" (+{more} more)" if more > 0 else ""
    shown = ", ".join(names[:_MAX_REPORTED_UNTYPED_SITES])
    more_files = len(files) - _MAX_REPORTED_UNTYPED_SITES
    file_suffix = f" (+{more_files} more)" if more_files > 0 else ""
    shown_files = ", ".join(
        Path(f).name for f in files[:_MAX_REPORTED_UNTYPED_SITES])
    return {
        "kind": CAVEAT_COMMUNITY_TYPED_RECEIVER,
        "entries": list(names),
        "files": list(files),
        "sites": sites,
        "method_calls": method_calls,
        "detail": (
            f"At {sites} of {method_calls} method call site(s) the receiver "
            f"has a type that a community catalogue file gives as a library "
            f"result, and nobody vouches for a community file "
            f"({shown_files}{file_suffix}). Those calls were classified by "
            f"that type; where the file is what typed the receiver, its type "
            f"is otherwise unknown — distinct method(s): {shown}{suffix}. To "
            f"vouch for a file, delete its `provenance: community` line."
        ),
    }


# Cap on the per-verdict structured drill-down evidence list (WI-kikis). A
# violated claim can have thousands of flows; the deduplicated ``evidence``
# list is bounded to this many DISTINCT flows so the JSON stays a reasonable
# size, while ``evidence_count`` still reports the true total and ``details``
# discloses the distinct count. 100 distinct source→sink paths is far more
# than a human triages by hand and comfortably covers the handful of distinct
# flows a high-count claim collapses to in practice.
_MAX_EVIDENCE_ROWS = 100


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class TaintFlowConstraint:
    """Taint-flow constraint for ADR-0017 claims.

    Attributes:
        source_taint: Taint label that must not reach the sink zone.
        prohibited_sink_zone: Zone where tainted data must not arrive.
        allowed_sanitizers: Sanitizer names that neutralize the taint (optional).
        include_command_line: Count flows that start at the program's own
            command line (``command_line_read``, WI-zidam). Default False:
            they are set aside and counted in ``command_line_flows``.
    """

    source_taint: str
    prohibited_sink_zone: str
    allowed_sanitizers: list[str] = None  # type: ignore[assignment]
    include_command_line: bool = False

    def __post_init__(self) -> None:
        if self.allowed_sanitizers is None:
            self.allowed_sanitizers = []


@dataclass
class Claim:
    """A security claim to verify against a boundary map or taint-flow analysis.

    Attributes:
        id: Unique identifier.
        text: Human-readable description.
        constraint_boundary: Which I/O boundary type to check (ADR-0016).
        constraint_must_not_exist: If true, the boundary must have 0 chains.
        constraint_max_chains: Maximum allowed chains for the boundary.
        constraint_taint_flow: Taint-flow constraint (ADR-0017, optional).
    """

    id: str
    text: str
    constraint_boundary: str = ""
    constraint_must_not_exist: bool = False
    constraint_max_chains: Optional[int] = None
    constraint_taint_flow: Optional[TaintFlowConstraint] = None


@dataclass
class ClaimVerdict:
    """Result of verifying a single claim.

    Attributes:
        claim_id: The claim's ID.
        claim_text: The claim's human-readable text.
        verdict: One of "confirmed", "confirmed_with_caveats", "violated",
            "inconclusive" (ADR-0033 Phase 3, WI-rolol; fourth value per
            ADR-0016 §4 and INV-pojib). ``confirmed``
            means the claim was actively checked and held on the
            analysis's own evidence; ``violated`` means specific evidence
            contradicted it; ``inconclusive`` means the verification
            couldn't proceed (no matching constraint, broken input data,
            missing catalog) — distinguished from ``confirmed`` to close
            the silent-confirm fall-through class (INV-bitig P0,
            INV-gobob, INV-mofih, INV-nufob).

            ``confirmed_with_caveats`` means the claim held, but part of
            the reasoning rests on something the tool could not verify or
            see (a repository-supplied sanitizer, an untyped receiver, a
            deferred crossing, and the other kinds listed under
            ``caveats``). It is a CONFIRMING verdict (see
            :data:`CONFIRMING_VERDICTS`), so the coverage gate still
            reaches it and blindness still downgrades it all the way to
            ``inconclusive``. See ``caveats`` for what qualified it.
        caveats: Structured qualifications on the verdict; empty when there
            are none. On a clean verdict a non-empty list is what makes it
            ``confirmed_with_caveats``; a ``violated`` verdict can carry
            :data:`CAVEAT_CHOICE_SHAPED_SOURCE`, and an ``inconclusive``
            verdict keeps whatever caveats its clean path raised before the
            coverage downgrade. Each entry is ``{"kind": ..., "entries":
            [...], "detail": ...}``. ``kind`` is the machine-branchable axis —
            one of the ``CAVEAT_*`` constants or ``deferred_crossing`` (see
            the module docstring) — and the structure is a LIST of typed
            entries rather than a bool so each new kind needs no new field.
        evidence_count: Number of I/O chains that violate the claim; 0 for a
            clean verdict, except the ``sink_before_source``-only path, whose
            ``confirmed_with_caveats`` counts the deferred flows it reports.
        details: Human-readable explanation.
        evidence: Bounded, deduplicated list of per-flow drill-down records for
            a violated taint claim (WI-kikis). Each entry carries
            ``source_symbol`` / ``sink_symbol`` (the graph node IDs a consumer
            uses to locate the exact edge), the corresponding primitive names,
            and the ``path`` (list of symbol IDs through the call graph). Empty
            for confirmed / inconclusive / boundary verdicts, except the
            ``sink_before_source``-only ``confirmed_with_caveats``, which lists
            its deferred flows. Capped at
            ``_MAX_EVIDENCE_ROWS`` DISTINCT flows — ``evidence_count`` remains
            the full total, so ``len(evidence) < evidence_count`` signals either
            verbatim-duplicate flows collapsed away or a high-count claim
            truncated to the cap.
        excluded_flows: Counts of flows that MATCHED the claim's constraint but
            were not counted against it, keyed by why (WI-bifob). Empty when
            nothing was excluded. This is a disclosure bucket in the D7 shape —
            a production default plus a labelled, counted account of what the
            default left out — not a silent filter. A silent drop would make
            the tool quieter without making it more honest, and a vanished
            count later reads as a mystery regression. Keys are ``migration_sourced`` plus one per rule that
            ``paths.classify_test_file`` can fire: ``test_sourced``,
            ``mock_sourced``, ``fixture_sourced``, ``benchmark_sourced``,
            ``test_support_sourced``, and ``declared_test_input_sourced`` for
            a source in a directory the analysed repository's own
            ``.hypergumbo.toml`` declares as test input (``test_input_dirs``,
            ADR-0004 point 10): a repository-supplied exclusion, so it is
            named apart from the path rules. The split exists because
            ``is_test_file`` is deliberately broad and reporting a ``benches/``
            path as ``test_sourced`` sends the reader looking for a test that
            does not exist. The split changes only the key, not which flows
            are excluded.
        flow_origins: Counts of the flows this verdict IS about, keyed by the
            io_primitives boundary their source came from (WI-vazal). Empty
            when there are no flows. The taint label alone cannot express
            this: ``AUTO_SOURCE_LABEL_MAP`` collapses ``net_recv``,
            ``ipc_recv``, ``db_read`` and ``navigation_read`` into the single label
            ``untrusted_input``, so "a request body reached the database" and
            "a row read from the database reached the database" are
            indistinguishable by label — and on an ORM-backed application the second
            dominates. This reports the split WITHOUT relabelling anything,
            so no already-published claim changes meaning. ``declared`` is the
            bucket for YAML-declared sources, which have no boundary.
        sanitized_flows: How many flows matched this claim's label and sink
            zone but were NOT counted against it because a sanitizer lies on
            every route (0 when none). The sibling of ``excluded_flows``, and
            the same D7 shape: pruning the flow into silence would leave a
            developer reading a clean verdict unable to tell "no
            path exists" from "a path exists and your ``encrypt()`` call is
            what makes it safe". Only the second tells them what breaks if
            they delete that call.
        analysis_methods: Counts of the flows this verdict IS about, keyed by
            HOW each was adjudicated (INV-karud clause c). Empty when there
            are no counted flows. Same shape and rationale as
            ``flow_origins``: the pipeline computes this and the consumer
            needs to see it. ``ddg`` means the ADR-0017 §3a walk found a data
            dependence; ``ddg_mixed`` means it did not confirm one -- a guard
            above the walk failed, or it ran and lost the value (a refuted flow
            is removed, never counted here) -- so inclusion rests on call-graph
            reachability; ``structural`` means no reaching-def data existed for
            the flow's source function and no walk was possible. ``confidence`` collapses the last two into
            ``approximate``, which is why this is the finer axis and the one
            worth carrying — "the analysis looked and found nothing" and "the
            analysis could not look" are different facts about a security
            verdict.
    """

    claim_id: str
    claim_text: str
    # axis: bounded-enum — "confirmed" / "confirmed_with_caveats" / "violated"
    # / "inconclusive"
    verdict: str
    evidence_count: int = 0
    details: str = ""
    evidence: list[dict[str, Any]] = field(default_factory=list)
    excluded_flows: dict[str, int] = field(default_factory=dict)
    flow_origins: dict[str, int] = field(default_factory=dict)
    analysis_methods: dict[str, int] = field(default_factory=dict)
    resource_naming_flows: int = 0
    """Flows excluded because the tainted value only NAMES the sink's resource.

    WI-bulag / arc T9. The twin of :attr:`sanitized_flows` and disclosed the
    same way: excluded from ``evidence_count`` but counted here, because a flow
    that reaches a sink and merely selects which file it acts on is a TRUE
    POSITIVE that is not USEFUL, and deleting it silently would make the
    verdict read as though no path existed.

    Fires only where the catalogue row declares the sink takes NO content
    argument (class R), so the exclusion is structural and uniform per sink.
    A mixed sink -- one taking both a resource name and content -- is never
    excluded, because the walk carries no argument identity and the flow might
    have reached the content.
    """
    trusted_sink_flows: int = 0
    """Flows excluded because their sink was DECLARED trusted (WI-lukoz).

    A project sink catalogue's ``trust_level: trusted`` says the sink is safe
    in context. Like :attr:`resource_naming_flows`, these flows leave
    ``evidence_count`` and are counted here and named in ``details``, so a
    clean verdict says what it set aside and on whose word.
    """
    command_line_flows: int = 0
    """Flows excluded because their source is the program's own command line.

    WI-zidam (owner ruling 2026-10-28). ``command_line_read`` mints
    ``untrusted_input`` because the launcher chose argv, as it chose stdin;
    measured on 10 repositories, the flows it adds were 10/10 true and 0/10
    useful -- a command-line tool doing with its arguments what it exists to
    do. So they leave ``evidence_count`` and are counted here, the
    :attr:`resource_naming_flows` shape. Zero on a claim that sets
    ``include_command_line: true``, which counts them as evidence instead.
    """
    sanitized_flows: int = 0
    withheld_flows: int = 0
    """Flows the §3a walk WITHHELD for this claim's (source label, sink zone)
    (WI-buzup, ADR-0017 §7b): the walk found no route it could follow, but it
    relied on a definition another name may reach. Not evidence and not
    removed; a confirming verdict with one reads ``inconclusive``
    (:func:`_withhold_for_unmodeled_alias`)."""
    caveats: list[dict[str, Any]] = field(default_factory=list)
    #: Language -> the pass IDs that produced the call edges this verdict rests
    #: on (WI-lagod). A clean verdict must name what it could not examine AND
    #: AT WHAT FIDELITY.
    analysis_fidelity: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Serialize to JSON-friendly dict."""
        return {
            "claim_id": self.claim_id,
            "claim_text": self.claim_text,
            "verdict": self.verdict,
            "evidence_count": self.evidence_count,
            "details": self.details,
            "evidence": self.evidence,
            "excluded_flows": self.excluded_flows,
            "flow_origins": self.flow_origins,
            "analysis_methods": self.analysis_methods,
            "sanitized_flows": self.sanitized_flows,
            "resource_naming_flows": self.resource_naming_flows,
            "trusted_sink_flows": self.trusted_sink_flows,
            "command_line_flows": self.command_line_flows,
            "withheld_flows": self.withheld_flows,
            "caveats": self.caveats,
            "analysis_fidelity": self.analysis_fidelity,
        }


@dataclass
class BoundaryCoverage:
    """Whether the I/O boundary analysis is trustworthy enough to *confirm* a
    zero-chain ``must_not_exist`` / within-limit ``max_chains`` claim.

    A clean (zero-chain) boundary verdict only means "this boundary is unused"
    if the analysis could actually have detected the I/O. Three blind spots make
    a clean verdict untrustworthy (WI-kajil / INV-bitig P0):

    * the analysis produced no call edges at all (empty repo, wrong cwd, or an
      unanalyzable input) — nothing could be traced to an I/O primitive; or
    * a *supported* language (one with an I/O catalog) was analyzed but
      produced zero call edges, so ``io_boundary`` saw none of its I/O — a
      missing-edge-production case, such as an analyzer that emits no edge
      for calls inside function bodies (F69.A1); or
    * the analysis called out to a module the catalog has no opinion about —
      ``requests``, ``sqlmodel``, ``boto3``. The first two spots ask "did this
      language produce ANY call edges", and a language producing hundreds of
      thousands passes them while every third-party I/O call goes unexamined.
      For example, an analysis of a project that imports ``requests`` may
      report ``fs_read`` chains, so it is demonstrably not blind — yet
      without this check "never sends data over the network"
      would read ``confirmed``: the analysis looked, could not classify
      ``requests``, and would report the silence as safety. See :func:`_adjudicate_external_modules` for the predicate and
      the residual it deliberately leaves open.

    When ``complete`` is ``False``, :func:`verify_claim` returns
    ``inconclusive`` instead of ``confirmed`` so verify-claims never asserts a
    boundary is unused on an analysis that couldn't see it. ``reason`` is a
    human-readable explanation surfaced in the verdict details.
    """

    complete: bool
    reason: str = ""
    #: Qualified primitive names where control leaves the process
    #: (``subprocess.run``, ``os.execv``), followed by the shipped non-I/O sink
    #: calls whose evaluated code or written markup the analysis cannot follow
    #: (``eval``, ``document.write`` -- INV-dudal). Populated only when opacity
    #: is what made coverage incomplete; empty otherwise.
    opaque_sites: list[str] = field(default_factory=list)
    #: True when those launch sites are the SOLE remaining blocker — every
    #: other coverage check passed. This is the difference between a
    #: DISCLAIMER and a QUALIFIED OPINION (ADR-0016 §4): "I could not form a
    #: view" versus "I examined everything I could see, except these named
    #: doors". Derived inside :func:`compute_boundary_coverage` rather than
    #: passed in, because a gate whose caller can forget to arm it fails open
    #: (INV-dabov).
    #:
    #: An opaque launch BESIDE a genuinely uncatalogued module is still
    #: blindness: the reader cannot tell which gap the silence came from, so
    #: the qualification is withheld.
    qualifying_only: bool = False
    #: Boundary -> call sites reaching a catalogued METHOD for that boundary
    #: through a receiver of unknown type (INV-fibis). Populated on EVERY
    #: coverage result, including a complete one, and that is the difference
    #: from :attr:`opaque_sites`: an untyped receiver does NOT make coverage
    #: incomplete — the residual in :func:`_adjudicate_external_modules`
    #: stands, deliberately — it QUALIFIES a verdict that is
    #: otherwise clean. Keyed by boundary so a caller cannot widen the scope by
    #: forgetting to apply it; see :func:`untyped_receiver_sites` for why an
    #: unscoped version of this signal is refused.
    untyped_receiver_sites: dict[str, list[str]] = field(default_factory=dict)
    #: The untyped-receiver call sites (labels, across every boundary and both
    #: arms) whose method name the catalogue lists in ``ambiguous_names``
    #: (WI-jiful). Read by the caveat to list those sites last and name them,
    #: never to drop one. Populated on EVERY coverage result, like its sibling.
    untyped_receiver_collisions: frozenset[str] = frozenset()
    #: SHADOWED boundary -> the deferred-crossing call sites that put it in
    #: shadow (ADR-0049 ruling 2 clause 3). Populated on EVERY coverage result,
    #: like :attr:`untyped_receiver_sites` and for the same reason.
    #:
    #: KEYED BY THE SHADOWED BOUNDARY, AND THAT IS THE WHOLE DESIGN. Opacity
    #: (:attr:`opaque_sites`) is TOTAL — control left the process, so every
    #: boundary is unexaminable and coverage goes incomplete for all of them.
    #: A deferred crossing is the opposite: we know exactly what we cannot see.
    #: ``ListenAndServe`` means inbound network data arrives somewhere this call
    #: does not name, and says nothing about whether the program writes files.
    #: Routing it through ``opaque_sites`` would send every server in every
    #: language to ``inconclusive`` on ``fs_write`` and ``env_read`` — a change
    #: that REPORTS LESS, on a gate that already withholds.
    #:
    #: Returning a MAP is what makes the scope structural rather than a rule a
    #: caller must remember: a caller that forgets to scope gets a dict, not a
    #: wrong answer. An unscoped version of the sibling signal is refused for
    #: the reason :func:`untyped_receiver_sites` gives.
    deferred_crossing_sites: dict[str, list[str]] = field(default_factory=dict)
    #: Boundary -> call sites reaching a catalogued method for it through a
    #: receiver typed from a relation-accessor NAME (see
    #: :data:`CAVEAT_ACCESSOR_NAME_RECEIVER`). The COMPLEMENT of
    #: :attr:`untyped_receiver_sites`: typing such a receiver removes it from
    #: that map, and without this one the disclosure would shrink every time the
    #: analyzer got better at inferring. Populated on EVERY coverage result and
    #: keyed by boundary, for the same fail-closed reasons as its sibling.
    accessor_name_receiver_sites: dict[str, list[str]] = field(default_factory=dict)
    #: ``(accessor-name-typed sites, method call sites)`` over the WHOLE
    #: analysis, unscoped by boundary -- the denominator its boundary-keyed
    #: sibling above structurally cannot supply. Populated on EVERY coverage
    #: result for the same fail-closed reason as the rest of this family.
    accessor_name_receiver_scope: tuple[int, int] = (0, 0)
    #: ``(untyped sites, method call sites, distinct method names)`` over the
    #: WHOLE analysis, unscoped by boundary (INV-fibis). Its sibling above
    #: answers "which calls did it see but not adjudicate FOR THIS BOUNDARY";
    #: this answers "how much of the analysis was closed-world at all", which is
    #: the question a name-keyed signal structurally cannot answer about a
    #: receiver whose type is unknown. Populated on EVERY coverage result for
    #: the same fail-closed reason as its sibling.
    unknown_receiver_scope: tuple[int, int, list[str]] = field(
        default_factory=lambda: (0, 0, []),
    )
    #: ``(sites, method call sites, distinct method names, community files)``
    #: for receivers holding a type a community library-signature row gives
    #: (:data:`CAVEAT_COMMUNITY_TYPED_RECEIVER`). Beside the field above
    #: because a site is in one or the other: a community row moves it here.
    community_typed_receiver_scope: tuple[int, int, list[str], list[str]] = field(
        default_factory=lambda: (0, 0, [], []),
    )
    #: Taint sink ZONE -> call sites reaching a catalogued sink for that zone
    #: through a receiver of unknown type (INV-nuhun). The taint arm's
    #: counterpart to :attr:`untyped_receiver_sites`, and carried on the same
    #: object so one run cannot disclose on the boundary arm and stay silent on
    #: the taint arm about the SAME call.
    #:
    #: Stamped by the CLI rather than by :func:`compute_boundary_coverage`,
    #: which is the one place in this dataclass where that is true and is a
    #: sequencing fact, not a design preference: the taint sink catalogue is
    #: loaded only when a taint claim or flag is present, which happens AFTER
    #: coverage is computed. The default is empty, so a run with no taint
    #: claims carries no taint disclosure — correct, because it reaches no
    #: taint verdict to qualify.
    untyped_receiver_zones: dict[str, list[str]] = field(default_factory=dict)
    #: Languages PRESENT in this analysis whose analyzer is declared not to
    #: emit an external instance-method call edge, and whose catalogue declares
    #: method-kind sinks that blindness therefore hides
    #: (:mod:`hypergumbo_core.analyzer_disclosure`).
    #:
    #: Carried here rather than recomputed per claim for the reason every other
    #: field on this object is: :func:`compute_boundary_coverage` is the one
    #: place a disclosure can be attached where no caller can forget it. Like
    #: :attr:`suppressed_sink_methods` and :attr:`construct_blind_sinks`, it is
    #: NOT derived from the edge set — it cannot be, which is the whole point —
    #: so its value comes from a declaration rather than a measurement of the
    #: run.
    method_call_blind_languages: list[str] = field(default_factory=list)
    #: Language -> ``(method-kind primitives, all primitives)`` of the catalogue
    #: this run resolved, for each of :attr:`method_call_blind_languages`
    #: (:func:`method_kind_count`). The scale the blindness caveat states, read
    #: from the run's own catalogues so it counts the rows that were matched
    #: (WI-tobit).
    method_kind_counts: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: Language -> the method names its analyzer declines to model that the
    #: language's own I/O catalogue declares as METHOD-kind sinks (INV-polad).
    #:
    #: Like :attr:`method_call_blind_languages` and
    #: :attr:`construct_blind_sinks`, this is not read off the edge set: the
    #: suppressed calls left no edge to read. It is the intersection of a
    #: DECLARATION (the analyzer's own denylist, which lives in
    #: ``analyzer_disclosure`` so there is one copy) with the shipped
    #: catalogue.
    suppressed_sink_methods: dict[str, list[str]] = field(default_factory=dict)
    #: Language -> the ``module.name`` rows its catalogue declares as
    #: METHOD-kind sinks that source reaches by a construct the analyzer emits
    #: no edge for (WI-zumoz). A declaration intersected with the shipped
    #: catalogue, for the same reason as its two neighbours: the construct
    #: left no edge to read.
    construct_blind_sinks: dict[str, list[str]] = field(default_factory=dict)
    #: Language -> the modules this analysis called into, that no row
    #: classified, and that a ``module_completeness`` grant -- shipped
    #: catalogue or overlay -- declared an EXAMINED negative (WI-lavut). The
    #: grants the uncatalogued-module gate PASSED on, and so the grants every
    #: confirmed verdict in the run rests on; collected in the same walk that
    #: computes the unknown set so the two cannot disagree. Run-level, like
    #: the gate: a run whose verdicts are all violated or withheld still
    #: lists what the gate passed, because the reader who then rows the
    #: withholding module gets a confirmed verdict resting on exactly these.
    #: Not the whole grant list, which for python runs to over a hundred
    #: modules and would be the always-there disclosure a reader discounts.
    load_bearing_grants: dict[str, list[str]] = field(default_factory=dict)
    #: Language -> the subset of :attr:`load_bearing_grants` that an OVERLAY
    #: granted and the built-in catalogue does not (WI-pogar,
    #: :func:`untraced_vouched_grants`): modules whose source this analysis did
    #: not read, vouched for by someone's dated grant rather than by a trace.
    #: The grant stands (ADR-0016 §7); every confirming verdict
    #: it supports says so in ``details``.
    untraced_vouched_grants: dict[str, list[str]] = field(default_factory=dict)
    #: Language -> pass IDs behind its call edges (WI-lagod). Carried here for
    #: the reason every field on this object is: one computation site the
    #: verdict paths share, so a caller cannot forget it.
    analysis_fidelity: dict[str, list[str]] = field(default_factory=dict)
    #: Language -> the name of a higher-fidelity backend INSTALLED on this
    #: machine that did NOT run. Passed in rather than derived, because
    #: "installed" is a fact about the machine and this module reasons about an
    #: edge set; deriving it here would mean this module shelling out.
    higher_fidelity_available: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Claim loading
# ---------------------------------------------------------------------------


class ClaimsFileError(Exception):
    """Raised by :func:`load_claims` when the claims YAML cannot be loaded
    as a well-formed set of claims.

    Covers four failure classes that would otherwise traceback or silently
    degrade the verdict stream — the META-jurig ``load_claims`` validation
    gate:

    * malformed YAML (``yaml.YAMLError``) — INV-zurih;
    * an unexpected root / claim / constraint shape — WI-fuhaf;
    * a ``constraint.boundary`` outside the io-boundaries vocabulary —
      INV-gobob / WI-ruzib;
    * an unrecognized field name, e.g. the typo ``constrant`` — WI-bopoz.

    It also covers a claims file that cannot be read at all (an ``OSError``
    such as a permission refusal) and a field of the wrong type.

    :func:`hypergumbo_core.commands.verify_claims.cmd_verify_claims` catches it, prints
    ``Error: <message>`` to stderr, and exits ``EXIT_BAD_INPUT`` (2) —
    distinct from ``1`` (a genuine ``violated`` verdict) so a CI gate keyed
    on ``rc == 0`` still fails closed on a typo'd claim without misreporting
    a security regression, distinct from ``4`` (an analysis that could not
    decide), and distinct from ``0`` so malformed input can never read as
    "all confirmed".
    """


# Field-name allowlists for the claims YAML (WI-bopoz). An unrecognized key
# is a typo or a misremembered field; accepting it would load a
# defaults-populated Claim whose ``inconclusive`` verdict is
# indistinguishable from a claim that legitimately lacks a checker.
# Rejecting unknown keys at load time makes the typo loud.
_ALLOWED_TOP_LEVEL_KEYS: frozenset[str] = frozenset({
    "claims", "extra_catalogs", "analysis_scope",
})

#: Valid values for the top-level ``analysis_scope:`` key. ``production`` is
#: the absent-key default and does not narrow anything; ``shipped_artifact``
#: narrows the proof to the packaging-declared source trees (INV-dabuf G1).
_ANALYSIS_SCOPES: frozenset[str] = frozenset({"production", "shipped_artifact"})
_ALLOWED_CLAIM_KEYS: frozenset[str] = frozenset({"id", "text", "constraint"})
_ALLOWED_CONSTRAINT_KEYS: frozenset[str] = frozenset(
    {"boundary", "must_not_exist", "max_chains", "taint_flow"},
)
_ALLOWED_TAINT_FLOW_KEYS: frozenset[str] = frozenset(
    {"source_taint", "prohibited_sink_zone", "allowed_sanitizers",
     "include_command_line"},
)
#: The sub-keys :func:`load_extra_catalog_paths` actually consumes (INV-sisod).
#:
#: WHY THE NESTED BLOCK IS CHECKED TOO. ``extra_catalogs`` is listed in
#: ``_ALLOWED_TOP_LEVEL_KEYS`` above, so the block itself is accepted; without
#: a check inside it an unknown sub-key would be silently discarded and the
#: run would continue as though the project had declared nothing — e.g.
#: ``taint_sources:`` in place of ``sources:`` would turn a ``violated``
#: (rc 1) into ``confirmed_with_caveats`` (rc 3) with no warning of any kind.
#:
#: The typo is an easy one: the sub-keys share their names with the FLAGS
#: (``--taint-sources`` / ``--taint-sinks`` / ``--taint-sanitizers``), and
#: ``verify-claims --help`` promises that "an unknown field name ... produces
#: a clear error and exit code 2 (not a silent pass)".
#:
#: DROPPING SANITIZERS IS SAFE; DROPPING SOURCES OR SINKS IS NOT. Fewer
#: sanitizers means more violations. Fewer sources or sinks means a claim the
#: repository's own catalogue would have violated comes back clean, which is
#: the false-all-clear direction.
_ALLOWED_EXTRA_CATALOG_KEYS: frozenset[str] = frozenset(
    {"sources", "sinks", "sanitizers", "io_primitives"},
)


def _did_you_mean(value: str, vocabulary) -> str:
    """Return a ``' Did you mean: ...?'`` suffix for close matches, else ''.

    Mirrors the subcommand did-you-mean hint in ``cli.py`` (difflib,
    cutoff 0.5) so a near-miss boundary or field name gets a correction.
    """
    import difflib

    close = difflib.get_close_matches(value, sorted(vocabulary), n=3, cutoff=0.5)
    if close:
        return f" Did you mean: {', '.join(close)}?"
    return ""


def _reject_unknown_keys(observed, allowed: frozenset[str], *, where: str) -> None:
    """Raise :class:`ClaimsFileError` if ``observed`` has a key outside ``allowed``.

    The message lists the offending key(s), the allowed set, and a
    did-you-mean hint for the first unknown key (WI-bopoz).
    """
    unknown = sorted(str(key) for key in observed if key not in allowed)
    if not unknown:
        return
    listed = ", ".join(repr(key) for key in unknown)
    allowed_list = ", ".join(sorted(allowed))
    hint = _did_you_mean(unknown[0], allowed)
    raise ClaimsFileError(
        f"unknown {where} field(s): {listed} (allowed: {allowed_list}).{hint}",
    )


def load_extra_catalog_paths(
    path: Path,
) -> tuple[list[Path], list[Path], list[Path], list[Path]]:
    """Read ``extra_catalogs:`` from a claims YAML and return its path lists.

    The claims file may declare project-local taint catalog files under a
    top-level ``extra_catalogs`` key (WI-votan)::

        extra_catalogs:
          sources:
            - taint/project_sources.yaml
            - taint/extra_sources_dir
          sinks:
            - taint/project_sinks.yaml
          sanitizers: []
          io_primitives:
            - overlays/python-http-clients.yaml

    Each entry is a YAML file or a directory of YAML files.  Relative
    paths resolve against the claims-file directory so a repo can keep
    its extra catalogs beside the claims document.

    Returns ``(sources, sinks, sanitizers, io_primitives)`` — each a list
    of ``Path`` values that callers can concatenate onto CLI-supplied
    paths.  The first three feed
    :func:`hypergumbo_core.taint.load_full_taint_catalog`; the fourth
    feeds :func:`hypergumbo_core.io_boundary.load_catalog` (INV-fotav).

    ``io_primitives`` is read HERE rather than through a second loader
    because ``extra_catalogs:`` is already the one place a claims file
    declares project-local knowledge, on the pattern ADR-0017 established
    for the taint arm.

    LENIENT, AND THAT IS SAFE. This function tolerates a missing key, a
    non-list value and a non-string entry, and its tests pin that. Each of
    those would silently discard catalogue input and can turn a ``violated``
    into a clean verdict, so :func:`load_claims` rejects all three through
    :func:`_validate_extra_catalogs` (INV-sisod), and it runs FIRST on the
    same file: by the time this function sees the block the shapes it
    tolerates cannot reach it from the CLI. The leniency is kept rather than
    duplicated: one home for the check, one home for the read.
    """
    content = path.read_text(encoding="utf-8")
    data = yaml.safe_load(content) or {}
    extras = data.get("extra_catalogs") or {}
    base_dir = path.parent

    def _resolve_rel(raw: object) -> list[Path]:
        if not raw:
            return []
        if not isinstance(raw, list):
            return []
        out: list[Path] = []
        for entry in raw:
            if not isinstance(entry, str):
                continue
            pp = Path(entry)
            if not pp.is_absolute():
                pp = base_dir / pp
            out.append(pp)
        return out

    return (
        _resolve_rel(extras.get("sources")),
        _resolve_rel(extras.get("sinks")),
        _resolve_rel(extras.get("sanitizers")),
        _resolve_rel(extras.get("io_primitives")),
    )


def load_analysis_scope(path: Path) -> str:
    """Read the top-level ``analysis_scope:`` declaration from a claims file.

    THE SCOPE LIVES IN THE CLAIMS FILE because the claims file is what a
    reader audits: a proof must not be quietly narrower than the document
    that states it. The runtime discloses the scope on stderr as well, the
    same double-entry bookkeeping overlays get.

    ``production`` (the absent-key default) narrows nothing.
    ``shipped_artifact`` narrows the walked edge population to the
    packaging-declared source trees (:func:`shipped_artifact_roots`), which
    fixes the denominator: when every claim governs the shipped CLI, a call
    from ``scripts/`` or a repo hook would otherwise block claims it cannot
    participate in, and any new import anywhere in the tree would break the
    proof (INV-dabuf).

    An unknown value is LOUD, not defaulted: silently reading a typo as
    ``production`` would hand the author back exactly the denominator they
    opted out of, and the mistake would present as verdicts that ignore the
    declaration — a fix that lands and changes nothing.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    scope = data.get("analysis_scope", "production")
    if scope not in _ANALYSIS_SCOPES:
        valid = ", ".join(sorted(_ANALYSIS_SCOPES))
        raise ClaimsFileError(
            f"unknown analysis_scope {scope!r} in {path}; valid scopes: "
            f"{valid}.",
        )
    return str(scope)


#: Directory names never walked for packaging metadata. Vendored and
#: environment trees carry pyproject.toml files that are somebody else's
#: packaging, not this repo's shipped surface.
_NON_PACKAGE_DIRS: frozenset[str] = frozenset({
    "node_modules", "vendor", "__pycache__",
})


def shipped_artifact_roots(repo_root: Path) -> list[str]:
    """Repo-relative source roots of what this repository SHIPS.

    THE BOUNDARY IS A FACT ABOUT PACKAGING, checkable independently of the
    analysis whose completeness is in question. Reachability scoping would be
    computed by the very analysis under test and so fail open by
    construction, and a hand-rolled path list (``scripts/``, ``.githooks/``)
    would ignore what the repo declares; reading ``pyproject.toml`` means a
    repo that ships shell as console entry points keeps it in scope, because
    its own metadata says so (INV-dabuf).

    Resolution, python packaging only (other ecosystems when a claims file in
    one needs it):

    - every non-hidden ``pyproject.toml`` carrying a ``[project]`` table
      names a package directory;
    - a package directory that is an ANCESTOR of another is a workspace
      wrapper, not a package, and is dropped — hypergumbo's own root
      pyproject sits above its real packages, and keeping it would widen the
      scope back to the whole repo, making the feature a no-op on the proof
      it exists for;
    - the shipped tree is ``<dir>/src`` when it exists (src layout), else
      ``<dir>`` itself (flat layout).

    NO METADATA IS AN ERROR, not an empty list: an empty root set would
    exclude every edge and report the resulting empty analysis as blindness,
    when the actual problem is that the declared scope has nothing to bind to.
    """
    candidates: list[Path] = []
    for pp in sorted(repo_root.rglob("pyproject.toml")):
        rel = pp.relative_to(repo_root)
        parts = rel.parts[:-1]
        if any(p.startswith(".") or p in _NON_PACKAGE_DIRS for p in parts):
            continue
        # REUSED, NOT REIMPLEMENTED: profile._load_toml already carries the
        # tomllib/tomli 3.10 fallback and the parse-failure-is-None contract.
        # A malformed manifest names no package.
        from .profile import _load_toml
        try:
            manifest = _load_toml(pp.read_text(encoding="utf-8"))
        except OSError:  # pragma: no cover — unreadable file names no package
            continue
        if not manifest or "project" not in manifest:
            continue
        candidates.append(pp.parent)
    kept = [
        d for d in candidates
        if not any(d != other and d in other.parents for other in candidates)
    ]
    if not kept:
        raise ClaimsFileError(
            f"analysis_scope: shipped_artifact declared but no pyproject.toml "
            f"with a [project] table was found under {repo_root} — the scope "
            f"has nothing to bind to. Remove the declaration or add packaging "
            f"metadata.",
        )
    roots = []
    for d in kept:
        src = d / "src"
        root = src if src.is_dir() else d
        roots.append(root.relative_to(repo_root).as_posix())
    return sorted(roots)


def edge_in_artifact(edge: dict[str, Any], roots: list[str]) -> bool:
    """Does this edge ORIGINATE in the shipped artifact?

    Judged on the src symbol's path slot: the proof asks what the shipped
    code does, and an edge is an action of its caller. Matching is at a path
    COMPONENT boundary, never a string prefix — ``packages/a/src-extras``
    shares a prefix with ``packages/a/src`` and no path component, and a
    string-prefix rule over names misfires in several languages.

    A src whose second slot is not a repo path (an external placeholder in
    caller position, a malformed id) is OUT: it is not shipped code, and the
    strict direction cannot suppress a detection — coverage gates only the
    all-clear.
    """
    src = str(edge.get("src", ""))
    if len(src.split(":")) < 5:
        return False
    # PATH SLOT VIA THE CHOKEPOINT (INV-divuf). ``parts[1]`` truncates any
    # colon-bearing path — ``dart:io`` would become ``dart`` — so a shipped-artifact
    # scope could silently exclude a file it was meant to include.
    path = symbol_path_slot(src)
    # A root of "." means a flat single-package repo whose package dir IS the
    # repo root; every repo-relative path is inside it.
    return any(
        root == "." or path == root or path.startswith(root + "/")
        for root in roots
    )


def node_in_artifact(
    node: dict[str, Any], roots: list[str], repo_root: Path,
) -> bool:
    """Does this node's FILE live in the shipped artifact?

    The language census walks NODES while the coverage check walks EDGES, and
    the two must describe one population (INV-sarum): with edges scoped and
    nodes not, bash / javascript / typescript would read as "analyzed but
    produced no call edges" and the analyzer-blind check would block every
    claim on languages the artifact does not contain.

    Judged on ``node["path"]``, RELATIVIZED first: js_ts nodes can carry
    absolute paths where every other analyzer computes a relative one, and
    matching the raw string against a relative root
    would silently drop a genuinely-shipped js file from the census — which
    disarms the analyzer-blind check for a language the artifact DOES contain,
    the confirming direction. A pathless node (an external symbol) is not a
    file of the artifact.
    """
    raw = node.get("path")
    if not raw:
        return False
    path = Path(str(raw))
    if path.is_absolute():
        try:
            path = path.relative_to(repo_root)
        except ValueError:
            return False
    posix = path.as_posix()
    return any(
        root == "." or posix == root or posix.startswith(root + "/")
        for root in roots
    )


def _parse_taint_flow(
    taint_flow_data: object,
    claim_id: str,
) -> Optional[TaintFlowConstraint]:
    """Validate and build the optional ``taint_flow`` sub-constraint (ADR-0017).

    ``None`` (key absent or explicit null) yields ``None``; a non-mapping or
    an unrecognized key raises :class:`ClaimsFileError` rather than being
    silently ignored.
    """
    if taint_flow_data is None:
        return None
    if not isinstance(taint_flow_data, dict):
        raise ClaimsFileError(
            f"taint_flow in claim '{claim_id}' must be a mapping, "
            f"got {type(taint_flow_data).__name__}.",
        )
    _reject_unknown_keys(
        taint_flow_data.keys(),
        _ALLOWED_TAINT_FLOW_KEYS,
        where=f"taint_flow in claim '{claim_id}'",
    )
    for key in ("source_taint", "prohibited_sink_zone"):
        _require_field_type(taint_flow_data, key, str, "a string", claim_id)
    include_command_line = taint_flow_data.get("include_command_line", False)
    if not isinstance(include_command_line, bool):
        # A string "false" is truthy; reading it as a flag would count the
        # flows the author asked to leave out.
        raise ClaimsFileError(
            f"taint_flow.include_command_line in claim '{claim_id}' must be "
            f"true or false, got {include_command_line!r}.",
        )
    return TaintFlowConstraint(
        source_taint=taint_flow_data.get("source_taint", ""),
        prohibited_sink_zone=taint_flow_data.get("prohibited_sink_zone", ""),
        allowed_sanitizers=taint_flow_data.get("allowed_sanitizers", []),
        include_command_line=include_command_line,
    )


#: ADR-0061 ruling 5: the tiers ``catalog_provenance["tiers"]`` groups every
#: loaded catalogue file under, always all four.
CATALOGUE_TIERS: tuple[str, ...] = ("builtin", "community", "yours", "in_repo")


@dataclass(frozen=True)
class LoadedCatalogueFile:
    """One catalogue file a verify-claims run read, before it is given a tier.

    ``shipped`` says the file came from the installed package, where the tier
    is its ``provenance:`` line alone. ``stage`` is ``"verify"`` for a file the
    verify step reads itself, and ``"analysis"`` for a file in one of the
    user's channels that the ANALYSIS reads while building the graph
    (frameworks.d, dataflow_patterns.d, library_signatures.d) -- listed because
    the operator placed it there, and marked because a graph served from cache
    was built by an earlier run. ``named`` says a command-line flag named the
    file: ADR-0061 ruling 1 makes it ``yours`` wherever it sits (WI-dagun).
    """

    family: str  # axis: free-text — a YAML_CATALOGS directory name, displayed and never branched on.
    path: Path
    shipped: bool
    stage: str = "verify"  # axis: bounded-enum
    named: bool = False


def catalogue_tiers(
    files: "Iterable[LoadedCatalogueFile]", repo_root: "Optional[Path]",
) -> dict[str, list[dict[str, str]]]:
    """Group loaded catalogue files by tier (ADR-0061 rulings 3-5).

    The tier is the file's own ``provenance:`` line where it says
    ``community``. Otherwise a shipped file is ``builtin`` only when it
    declares ``provenance: builtin`` (any other shipped file is
    ``community``), a file a command-line flag named is ``yours`` (ruling 1:
    naming it opts it in), and any other file the operator or the
    repository supplied is named by
    LOCATION: ``in_repo`` when it lives inside the analysed repository,
    ``yours`` when it does not. A claims file's ``extra_catalogs`` are not
    named, so an in-repo one stays ``in_repo``. A file
    inside the repository -- whatever its tier -- carries its git state
    (``committed`` / ``modified`` / ``untracked``), which is what hypergumbo
    can check about who wrote it.

    Describing must not fail a run it only reports on, so a file that cannot
    be re-read here is listed by its location alone (the real load already
    succeeded or already failed loudly).
    """
    from .in_repo_catalogues import git_state, is_inside
    from .yaml_catalogs import (
        declares_builtin,
        declares_community,
        displayed_retrieved,
        safe_load_once,
    )

    out: dict[str, list[dict[str, str]]] = {tier: [] for tier in CATALOGUE_TIERS}
    seen: set[tuple[str, str]] = set()
    for item in files:
        key = (item.family, str(Path(item.path).resolve()))
        if key in seen:
            continue
        seen.add(key)
        try:
            data = safe_load_once(Path(item.path).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):  # pragma: no cover - see docstring
            data = None
        entry = {"family": item.family, "path": str(item.path)}
        if item.stage != "verify":
            entry["stage"] = item.stage
        # A shipped file is builtin only when it says so (WI-fuzat).
        community = declares_community(data) or (
            item.shipped and not declares_builtin(data))
        if community:
            # A stranger's file: its date is shown as a day or not at all.
            entry["retrieved"] = displayed_retrieved(
                data.get("retrieved") if isinstance(data, dict) else None, missing="")
        inside = (
            not item.shipped and repo_root is not None
            and is_inside(repo_root, item.path)
        )
        if inside:
            assert repo_root is not None
            entry["git_state"] = git_state(repo_root, item.path)
        if community:
            tier = "community"
        elif item.shipped:
            tier = "builtin"
        else:
            tier = "in_repo" if inside and not item.named else "yours"
        out[tier].append(entry)
    return out


#: The catalogue layers a verdict can rest on, in ASCENDING precedence within
#: each kind. Fixed and always emitted so a consumer never has to read a
#: missing key as "none" — the same convention ``dataflow_coverage`` follows.
_PROVENANCE_KINDS: tuple[str, ...] = (
    "io_primitives",
    "taint_sources",
    "taint_sinks",
    "taint_sanitizers",
)


def catalog_provenance(
    layers: "Mapping[str, tuple[Sequence[Path], Sequence[Path]]]",
    shipped_default_languages: "Optional[Iterable[str]]" = None,
    load_bearing: "Optional[Mapping[str, Sequence[str]]]" = None,
    catalog_languages: "Optional[Iterable[str]]" = None,
    include_default_overlays: bool = True,
    *,
    tier_files: "Sequence[LoadedCatalogueFile]" = (),
    repo_root: "Optional[Path]" = None,
    io_overlay_origins: "Sequence[tuple[Path, str]]" = (),
    untraced_vouched: "Optional[Mapping[str, Sequence[str]]]" = None,
    omitted_overlays: "Sequence[tuple[Path, str]]" = (),
    named_community: "Sequence[tuple[Path, str, str]]" = (),
    omitted_taint: "Sequence[tuple[Path, str, str]]" = (),
) -> dict[str, Any]:
    """Record which catalogues a verdict was computed against (INV-zosun).

    THE PROBLEM THIS EXISTS FOR. Without it, a ``confirmed`` reached against
    the shipped catalogue and a ``confirmed`` reached against a repo-supplied
    overlay would be byte-identical, in the text output and in the ``--json``
    envelope alike. A stderr line naming the overlay path is not attached to
    the verdict, is absent from the envelope, and is gone the instant anyone
    redirects the output.

    THAT IS NOT COSMETIC, because a catalogue row is not a detection-only
    grant. A call the catalogue CLASSIFIED is what *examined* means
    (INV-buzab), so a row carrying the wrong boundary converts an unexamined
    call into an examined one that produces no chain for the boundary actually
    claimed. For one fixture posting ``os.environ["API_KEY"]`` through
    ``requests.post``, claim "never sends data over the network", the middle
    run being the control that proves the row matched::

        no overlay                            inconclusive   rc 4
        requests.post declared net_send       violated       rc 1
        requests.post declared fs_read        CONFIRMED      rc 0

    THE TWO LAYERS ARE KEPT APART ON PURPOSE. A catalogue passed on the
    command line comes from whoever RAN the tool. One reached through the
    claims file's ``extra_catalogs:`` travels WITH the repository — and when
    the claims file and its catalogues live inside the tree under analysis,
    the subject is supplying its own grading criteria. For example, a directory
    holding ``main.py``, ``claims.yaml`` and an overlay filing
    ``requests.post`` under ``fs_read`` returns ``confirmed`` rc 0, where the
    same repo without the ``extra_catalogs:`` line returns ``inconclusive``
    rc 4. Collapsing the layers would report THAT a catalogue was used while
    hiding WHO supplied it, which is the more decision-relevant half.

    THIS CHANGES NO VERDICT. It is disclosure, deliberately chosen over
    restriction: refusing user catalogues would close the case ADR-0016 §27
    created the overlay channel for (cataloguing third-party egress so it
    becomes visible). The honest gap is not that users can extend the
    catalogue; it is when doing so leaves no trace on the answer.

    Args:
        layers: kind -> (CLI-supplied paths, claims-file-supplied paths).
            Every key in :data:`_PROVENANCE_KINDS` is emitted whether or not
            it appears here.

    NAMING THE FILE IS NOT ENOUGH FOR ONE KIND OF LINE (INV-tabaf). Everything
    a user can write ADDS knowledge except ``module_completeness``, which
    converts the ABSENCE of knowledge into evidence: it is a CLOSED-WORLD claim
    that an unmatched call into that module is an EXAMINED negative. For
    example, a six-line overlay with zero primitive rows and one entry for
    ``telnetlib`` turns the INV-buzab exfiltration fixture from
    ``inconclusive`` rc 4 to ``confirmed`` rc 0. A reader holding
    ``io_primitives: overlays/deps.yaml [claims-file extra_catalogs]`` cannot
    tell whether that file added a ``requests.post`` row or vouched for the
    whole of ``telnetlib``, and those are not comparable claims. So the grants
    are enumerated separately, by MODULE.

    EVERY LOADED FILE, BY TIER (ADR-0061 ruling 5, INV-gumom). ``layers``
    names only what came from the command line and the claims file, so a
    verdict resting on ``config.toml``, the user's ``<family>.d/`` channels or
    a repository's own ``.hypergumbo.toml`` names none of them there. ``tiers`` lists
    every file in ``tier_files`` under ``builtin`` / ``community`` / ``yours``
    / ``in_repo`` (:func:`catalogue_tiers`), and ``io_overlay_origins`` -- each
    I/O overlay path with where it came from -- lets the completeness grants of
    the config-tier and channel files be named like the flag's. A grant in a
    COMMUNITY file is withheld at load (INV-lamap), whatever path loaded it,
    so it is listed under ``withheld_completeness_grants`` instead -- for the
    CLI flag and the claims file exactly as for the config tiers and channel
    directories.

    ONLY LOADED FILES ARE DESCRIBED (INV-dozav). ``--no-default-overlays``
    drops every community overlay before the load, one named by flag or
    claims file included, so ``layers`` and ``io_overlay_origins`` must hold
    the files that survived; ``omitted_overlays`` -- each dropped path with
    its origin -- is listed under ``omitted_community_overlays``. None of an
    omitted file's rows or grants was used, so it is not user-supplied input
    and its grant is not "withheld": the run never read it.

    A NAMED FILE'S TIER IS ITS LINE TOO (ADR-0061 ruling 3). A taint file or
    I/O overlay a flag or the claims file named that declares ``provenance:
    community`` loads as a community row: it only adds, its sanitizers are
    withheld and so are its completeness grants. So the caller leaves it out
    of ``layers`` -- which hold the user-supplied input a verdict rests on --
    and passes it as ``named_community`` (``(path, origin, family)``), listed
    under ``named_community_files`` (an overlay's grants still go to
    ``withheld_completeness_grants``); ``tiers`` lists it under
    ``community``. Under ``--no-default-overlays`` the caller passes a taint
    file, with any community file in the user's ``taint_*.d`` channels and
    ``function_summaries.d``, as ``omitted_taint`` instead, listed under
    ``omitted_community_overlays`` with its ``family`` (an omitted overlay
    arrives as ``omitted_overlays``).

    Returns:
        ``{"user_supplied": bool, "layers": {kind: {"cli": [...],
        "claims_file": [...]}}, "completeness_grants": [...],
        "withheld_completeness_grants": [...], "omitted_community_overlays":
        [{"path", "origin"[, "family"]}], "named_community_files":
        [{"family", "path", "origin"}], "tiers": {tier: [...]},
        "kind_adjudication": {...}}`` — paths as strings, exactly as the user
        wrote them, so a reader can find the file; one grant record per overlay
        that vouched for at least one module (``modules`` when the grant
        applied, ``count`` when it was withheld); and
        :func:`~.io_boundary.kind_assertion_census` over ``catalog_languages``,
        which is how much of what the rows ASSERT has been argued for in
        writing. Every key is always present, so a consumer never reads a
        missing one as zero. ``user_supplied`` is true when any file came from
        the operator or the repository -- the flag, the claims file, the
        config tiers or a channel directory.
    """
    from .io_boundary import default_overlays, kind_assertion_census

    out: dict[str, dict[str, list[str]]] = {}
    any_user = False
    for kind in _PROVENANCE_KINDS:
        cli_paths, claims_paths = layers.get(kind, ((), ()))
        cli_list = [str(p) for p in cli_paths]
        claims_list = [str(p) for p in claims_paths]
        any_user = any_user or bool(cli_list) or bool(claims_list)
        out[kind] = {"cli": cli_list, "claims_file": claims_list}
    io_cli, io_claims = layers.get("io_primitives", ((), ()))
    # ONE partition for every origin (INV-kobam). ``load_catalog`` withholds a
    # community file's grants whatever path loaded it, so the disclosure asks
    # the same question of the flag's and the claims file's files as of the
    # config tiers' -- skipping it for those two would list a withheld grant
    # as an applied one. The flag and claims-file paths are read from ``layers``
    # (which every caller supplies) and skipped in ``io_overlay_origins`` only
    # so they are not listed twice.
    #
    # A community overlay a flag or claims file named is not in ``layers``
    # (ADR-0061 ruling 3: it is a community row, passed as
    # ``named_community``), but its grants are still withheld ones to list.
    sources: list[tuple[Path, str]] = [
        *((Path(p), "cli") for p in io_cli),
        *((Path(p), "claims_file") for p in io_claims),
        *((Path(p), origin) for p, origin, family in named_community
          if family == "io_primitives"),
        *((Path(p), origin) for p, origin in io_overlay_origins
          if origin not in ("cli", "claims_file")),
    ]
    grants: list[dict[str, Any]] = []
    withheld: list[dict[str, Any]] = []
    for path, origin in sources:
        applied, held = _partition_completeness_grants(path, origin)
        grants.extend(applied)
        withheld.extend(held)
    tiers = catalogue_tiers(tier_files, repo_root)
    any_user = any_user or bool(tiers["yours"]) or bool(tiers["in_repo"])
    # THE THIRD STATE (ADR-0047). ``user_supplied`` is a boolean and this is a
    # value neither of its settings describes: hypergumbo SHIPPED these rows
    # and does not vouch for them. Collapsing it into "shipped, therefore
    # vouched" overstates them; collapsing it into "user-supplied" blames the
    # user for a file they never wrote. Either re-opens the INV-zosun gap the
    # disclosure exists to close, so it is reported as its own key and
    # ``user_supplied`` keeps meaning exactly what it meant.
    shipped: list[dict[str, str]] = []
    for lang in sorted(shipped_default_languages or ()):
        for overlay in default_overlays(lang):
            shipped.append({
                "language": lang,
                "file": overlay.path.name,
                "provenance": overlay.provenance,
                "retrieved": overlay.retrieved,
            })
    # The only RUN-DERIVED key in this block (WI-lavut). ``completeness_grants``
    # above lists what the overlay FILES vouch for; this lists what THIS
    # verdict rested on, shipped catalogue and overlay alike -- the modules the
    # gate declared examined negatives because a grant said so. Empty when the
    # caller passes no ``load_bearing`` and when nothing was load-bearing, so
    # the key is always present and a consumer can rely on it. Each row also
    # names the modules only an OVERLAY vouched for
    # (``BoundaryCoverage.untraced_vouched_grants``) -- source this analysis
    # did not read, confirmed on a grant rather than a trace. Always present,
    # empty when every grant was the built-in catalogue's (WI-pogar).
    _untraced = untraced_vouched or {}
    bearing = [
        {"language": lang, "modules": sorted(mods),
         "untraced_vouched": sorted(_untraced.get(lang, ()))}
        for lang, mods in sorted((load_bearing or {}).items()) if mods
    ]
    # INV-nular. The three keys above answer "whose rows were these?"; this one
    # answers a question none of them touch -- how much of what the rows ASSERT
    # has been checked. A row binds a NAME to a boundary KIND, and being a
    # shipped, vouched-for, non-user-supplied row says nothing about whether the
    # named primitive performs that boundary operation. The unargued remainder
    # is disclosed here rather than swept, and the count is DERIVED on every
    # run because a figure restated by hand drifts.
    census = kind_assertion_census(
        catalog_languages or (),
        include_default_overlays=include_default_overlays,
    )
    return {
        "user_supplied": any_user,
        "layers": out,
        "completeness_grants": grants,
        "withheld_completeness_grants": withheld,
        "omitted_community_overlays": [
            {"path": str(p), "origin": origin} for p, origin in omitted_overlays
        ] + [
            {"path": str(p), "origin": origin, "family": family}
            for p, origin, family in omitted_taint
        ],
        "named_community_files": [
            {"family": family, "path": str(p), "origin": origin}
            for p, origin, family in named_community
        ],
        "tiers": tiers,
        "shipped_default": shipped,
        "load_bearing_grants": bearing,
        "kind_adjudication": census,
    }


def _partition_completeness_grants(
    path: Path, origin: str,
) -> "tuple[list[dict[str, Any]], list[dict[str, Any]]]":
    """``(applied, withheld)`` grant records for one overlay file.

    A file declaring ``provenance: community`` has its grants withheld at load
    for every origin (ADR-0061 ruling 2, INV-lamap), so its records go in the
    second list; the tier is the file's own line, never where it came from.
    An applied record lists its ``modules``; a withheld one holds their
    ``count`` instead.
    The declaration is read only when the file vouches for something, and only
    after :func:`_completeness_grants` re-read it successfully, so the read
    cannot raise on a file the describe step had to skip.
    """
    from .io_boundary import overlay_declares_community

    records = _completeness_grants([path], origin)
    if records and overlay_declares_community(path):
        # A community file may be a stranger's, and this record is reported
        # whether or not a row of the file matched: its module names are its
        # own text, so the record carries their COUNT and the path, and a
        # reader who wants the names opens the file.
        return [], [
            {"path": r["path"], "origin": r["origin"], "language": r["language"],
             "count": len(r["modules"])}
            for r in records
        ]
    return records, []


def _completeness_grants(
    paths: "Sequence[Path]", origin: str,
) -> list[dict[str, Any]]:
    """One record per overlay that vouches for at least one module.

    THE OVERLAY IS LOADED A SECOND TIME HERE, PURELY TO DESCRIBE IT, and that
    is why every failure is swallowed. The real load has already happened by
    the time a verdict exists — if the overlay was malformed the run ended with
    an error, and if it was fine this one will be too. A describe-step that can
    fail a run it is only reporting on turns a disclosure into an outage, so
    the exception arm returns nothing and the INV-zosun path line still names
    the file.

    ``module_completeness`` is an ``io_primitives`` concept, so only that layer
    is scanned; looking for the key in a taint catalogue would be looking for
    it in a schema that has none.
    """
    import logging

    from .io_boundary import load_overlay_catalog

    grants: list[dict[str, Any]] = []
    for path in paths:
        try:
            overlay = load_overlay_catalog(Path(path))
        except Exception as exc:
            # Logged rather than swallowed silently, but still not raised: see
            # the docstring. Debug level because on the only path that reaches
            # here the user has already been told, loudly, by the real load.
            logging.getLogger(__name__).debug(
                "completeness-grant disclosure could not re-read %s: %s",
                path, exc,
            )
            continue
        modules = sorted(overlay.module_completeness)
        if not modules:
            continue
        grants.append({
            "path": str(path),
            "origin": origin,
            "language": overlay.language,
            "modules": modules,
        })
    return grants


def render_catalog_provenance_text(provenance: dict[str, Any]) -> list[str]:
    """The same disclosure for a reader who did not ask for JSON.

    A disclosure that exists only under ``--json`` is half shipped (INV-karud
    a3). The run-level notes (the ``kind_adjudication`` census, shipped
    community overlays, load-bearing grants, omitted / named-community files,
    withheld grants) render whenever they have content; the USER-SUPPLIED
    block renders only when ``user_supplied`` is true.
    """
    lines: list[str] = []
    # INV-nular, FIRST because it is the most general fact on the page: it is
    # true of every row the run loaded, where the blocks below are each about
    # some subset (community rows, grant-bearing rows, user rows). Rendered
    # unconditionally when the run had any rows at all -- the disclosure
    # obligation is hypergumbo's own, the same reason ADR-0047 ruling 6 renders
    # the community-overlay note without waiting to be asked.
    census = provenance.get("kind_adjudication") or {}
    names = int(census.get("names") or 0)
    if names:
        argued = int(census.get("names_with_rationale") or 0)
        community = int(census.get("community_overlay_names") or 0)
        lines.append("")
        lines.append(
            "NOTE: a catalogue row binds a primitive NAME to a boundary KIND "
            "by citation; nothing",
        )
        lines.append(
            "  checks that the named primitive performs that operation. "
            "Behind these verdicts:",
        )
        lines.append(
            f"    {names} name-to-boundary assertions, {argued} under an entry "
            f"that argues the kind in",
        )
        lines.append(
            f"    writing, {names - argued} name-bound and UNVERIFIED.",
        )
        if community:
            lines.append(
                f"    {community} more come from community overlays and are "
                f"unverified by construction.",
            )
        lines.append(
            "  A written rationale is what the catalogue RECORDS. It is not "
            "the same set as",
        )
        lines.append(
            "  \"semantically adjudicated\", which no row records, so the "
            "figure is a floor on",
        )
        lines.append(
            "  scrutiny and not a measure of it.",
        )
        lines.append(
            "  Enforced mechanically: a name whose DIRECTION contradicts its "
            "boundary fails CI, though",
        )
        lines.append(
            "  only for names that state a direction at all; a primitive under "
            "several boundaries",
        )
        lines.append(
            "  declares WHY (mode / simultaneous / call-site-undecidable / a "
            "stated open question);",
        )
        lines.append(
            "  and one stream-gated in both directions is refused at load.",
        )
    shipped = provenance.get("shipped_default") or []
    if shipped:
        # ADR-0047 ruling 6. Rendered even when nothing was user-supplied,
        # because the disclosure obligation is hypergumbo's own here: these
        # are rows IT shipped and does not vouch for.
        lines.append("")
        lines.append(
            "NOTE: these verdicts loaded COMMUNITY catalogue rows that "
            "hypergumbo does not vouch for.",
        )
        for row in shipped:
            lines.append(
                f"  io_primitives: {row['file']}  "
                f"[shipped default, {row['language']}, "
                f"retrieved {row['retrieved']}]"
            )
        lines.append(
            "  They make third-party I/O visible; they never license a clean "
            "verdict — a call they",
        )
        lines.append(
            "  classify still counts as unexamined, so no claim is confirmed "
            "on their strength.",
        )
    bearing = provenance.get("load_bearing_grants") or []
    if bearing:
        # WI-lavut. Rendered whether or not anything was user-supplied: a
        # shipped catalogue's grant turns the same gate off as an overlay's,
        # and a clean verdict resting on one must say so.
        lines.append("")
        lines.append(
            "NOTE: the coverage gate PASSED these modules on completeness "
            "grants -- the analysis called into them,",
        )
        lines.append(
            "  no row classified the call, and a dated audit declared the "
            "module fully enumerated, so the unmatched",
        )
        lines.append(
            "  call counts as an EXAMINED negative (closed-world). Every "
            "confirmed verdict above rests on them:",
        )
        for row in bearing:
            lines.append(f"    {row['language']}: {', '.join(row['modules'])}")
        untraced_rows = [r for r in bearing if r.get("untraced_vouched")]
        for row in untraced_rows:
            # WI-pogar / ADR-0016 §7: the grant stands, and says what it is.
            lines.append(
                f"  Of these, an overlay -- not the built-in catalogue -- "
                f"vouched for {row['language']}: "
                f"{', '.join(row['untraced_vouched'])}; their source was not "
                f"analysed (untraced dependency).",
            )
        lines.append(
            "  A wrong entry here is a false all-clear; the audits are dated in "
            "the catalogue's module_completeness block.",
        )
    # INV-dozav: BEFORE the user-supplied early return, because a run whose
    # only user input was omitted has none left -- and the omission is still
    # worth a line on the page, not only on stderr.
    omitted = provenance.get("omitted_community_overlays") or []
    if omitted:
        lines.append("")
        lines.append(
            f"NOTE: {len(omitted)} catalogue file(s) omitted by "
            f"--no-default-overlays (they declare provenance: community);",
        )
        lines.append(
            "  none of their rows or completeness grants was used:",
        )
        for entry in omitted:
            lines.append(
                f"    {entry.get('path')}  [{_grant_origin_label(entry)}]",
            )
    # ADR-0061 ruling 3: a community taint file a flag or claims file named
    # is a COMMUNITY row, not user-supplied input -- so it is named here, in
    # the same words as the JSON's ``named_community_files``, and never in the
    # user-supplied block below.
    named_community = provenance.get("named_community_files") or []
    if named_community:
        lines.append("")
        lines.append(
            f"NOTE: {len(named_community)} catalogue file(s) named by flag or "
            f"claims file declare provenance: community,",
        )
        lines.append(
            "  so they loaded as COMMUNITY rows: they only add -- a sanitizer "
            "never clears a flow, a",
        )
        lines.append(
            "  completeness grant never applies. Delete the line to "
            "vouch for a file:",
        )
        for entry in named_community:
            lines.append(
                f"    {entry.get('path')}  [{_grant_origin_label(entry)}]",
            )
    # INV-kobam's withheld grants, BEFORE the user-supplied early return: the
    # file that carries one declares provenance: community, so it is not user
    # input (ADR-0061 ruling 3) and a run with nothing else of the user's
    # would otherwise list the grant in JSON and never on the page.
    withheld = provenance.get("withheld_completeness_grants") or []
    if withheld:
        lines.append("")
        lines.append(
            "NOTE: WITHHELD GRANTS — these files declare provenance: community, "
            "so their completeness",
        )
        from .plugin_commands import vouch_hint
        lines.append(
            "  grants did not apply; delete the line to vouch for "
            "a file:" + vouch_hint(str(grant.get("path")) for grant in withheld),
        )
        for grant in withheld:
            label = _grant_origin_label(grant)
            lines.append(
                f"    {grant.get('language')}: {grant.get('count')} grant(s)",
            )
            lines.append(f"      from {grant.get('path')}  [{label}]")
    if not provenance.get("user_supplied"):
        return lines
    lines += [
        "",
        "NOTE: these verdicts were computed against USER-SUPPLIED catalogue "
        "input.",
    ]
    named: set[str] = set()
    for kind, layer in sorted(provenance.get("layers", {}).items()):
        for origin, label in (("cli", "CLI flag"),
                              ("claims_file", "claims-file extra_catalogs")):
            for path in layer.get(origin, []):
                named.add(str(path))
                lines.append(f"  {kind}: {path}  [{label}]")
    # ADR-0061 ruling 5 (INV-gumom): the files no flag or claims file named --
    # config.toml, the user's channels, the repository's own .hypergumbo.toml.
    tiers = provenance.get("tiers") or {}
    for entry in tiers.get("yours") or []:
        if entry["path"] not in named:
            lines.append(f"  {entry['family']}: {entry['path']}  [yours]")
    for entry in tiers.get("in_repo") or []:
        lines.append(
            f"  {entry['family']}: {entry['path']}  "
            f"[in-repo, {entry.get('git_state', 'untracked')}]"
        )
    lines.append(
        "  A verdict is only as truthful as the catalogue behind it: a row "
        "with the wrong",
    )
    lines.append(
        "  boundary makes a call count as EXAMINED without producing a chain "
        "for the",
    )
    lines.append(
        "  boundary claimed. Where a claims-file catalogue ships inside the "
        "analysed repo,",
    )
    lines.append("  the repository is supplying its own criteria.")

    # INV-tabaf: the ONE line that needs naming by MODULE. Everything else a
    # user writes ADDS knowledge; a completeness grant converts the ABSENCE of
    # knowledge into evidence, so a reader who cannot see what was vouched for
    # cannot weigh the verdict. Rendered as its own block rather than folded
    # into the path list above, because "this file was used" and "this file
    # closed the world over telnetlib" are not the same size of fact.
    grants = provenance.get("completeness_grants") or []
    if grants:
        lines.append("")
        lines.append(
            "  COMPLETENESS GRANTS — these modules were vouched for as fully "
            "enumerated,",
        )
        lines.append(
            "  so an unmatched call into one counts as an EXAMINED negative "
            "(closed-world):",
        )
        for grant in grants:
            label = _grant_origin_label(grant)
            modules = ", ".join(grant.get("modules") or ())
            lines.append(
                f"    {grant.get('language')}: {modules}",
            )
            lines.append(
                f"      from {grant.get('path')}  [{label}]",
            )
    return lines


#: How the text rendering names where a completeness grant came from.
_GRANT_ORIGIN_LABELS: dict[str, str] = {
    "cli": "CLI flag",
    "claims_file": "claims-file extra_catalogs",
    "user_channel": "your io_primitives.d",
    "config": "your config.toml",
    "in_repo_config": "the repository's .hypergumbo.toml, opted in",
}


def _grant_origin_label(grant: "Mapping[str, Any]") -> str:
    """The text rendering's name for a grant record's origin, else the raw one.

    Shared by the applied, the withheld, the omitted and the named-community
    blocks so all four say where a file came from in the same words. A record
    carrying a ``family`` (a taint file) names it too, and its channel is that
    family's ``.d`` directory, not io_primitives.d.
    """
    origin = str(grant.get("origin"))
    family = grant.get("family")
    if family is None:
        return _GRANT_ORIGIN_LABELS.get(origin, origin)
    if origin == "user_channel":
        return f"your {family}.d"
    return f"{_GRANT_ORIGIN_LABELS.get(origin, origin)}, {family}"


def validate_taint_flow_vocabulary(
    claims: list["Claim"],
    source_labels: "AbstractSet[str]",
    sink_zones: "AbstractSet[str]",
) -> None:
    """Reject a ``taint_flow`` claim naming a label or zone nothing can match.

    THE TAINT HALF OF THE VOCABULARY RULE (INV-todas). ``load_claims``
    validates ``constraint.boundary`` against ``KNOWN_IO_BOUNDARIES``
    (INV-gobob / WI-ruzib) because *"An unknown value here would otherwise
    make verify_claim's boundary_map.entries.get return None → chain_count 0 →
    silent 'confirmed'."* The taint arm has the identical shape —
    :func:`verify_claim` keeps only findings where
    ``f.taint_label == tf.source_taint and f.sink_zone ==
    tf.prohibited_sink_zone`` — so an unknown label or zone matches nothing
    and the claim would report clean. For one fixture that really leaks
    (``os.environ["API_KEY"]`` written through ``open(...).write``)::

        source_taint: secret_material          -> would confirm (FAILS OPEN)
        prohibited_sink_zone: host_filesystem  -> would confirm (FAILS OPEN)
        boundary: net_sends                    -> Error      rc 2   fails CLOSED
        (correct: host_secret / host_fs)       -> violated   rc 1   control

    WHY IT TAKES THE VOCABULARIES AS ARGUMENTS INSTEAD OF DERIVING THEM.
    ``KNOWN_IO_BOUNDARIES`` is a constant; these are not. A project-local
    ``--taint-sinks`` file may declare a zone no built-in catalogue mentions,
    so the sets must come from the RESOLVED catalogue — which is why the caller
    is ``cmd_verify_claims`` after ``load_full_taint_catalog``, not
    ``load_claims``. Passing them in also keeps the heavy ``taint`` import out
    of this module's import path.

    DISCLOSED COST: because the resolved catalogue is assembled after the
    behavior map, a typo is reported after analysis rather than before it.
    That is strictly better than confirming, and worse than failing fast;
    hoisting the catalogue load ahead of ``_get_or_run_analysis`` would fix
    it.

    Raises:
        ClaimsFileError: naming the offending value, the full vocabulary, and
            a did-you-mean suffix — the vocabulary is not discoverable
            anywhere else on the error path.
    """
    for claim in claims:
        tf = claim.constraint_taint_flow
        if tf is None:
            continue
        for value, vocabulary, field_name in (
            (tf.source_taint, source_labels, "source_taint"),
            (tf.prohibited_sink_zone, sink_zones, "prohibited_sink_zone"),
        ):
            # An EMPTY value is a different defect (an absent key) and is left
            # to the existing shape validation; refusing it here would change
            # the error a malformed claim already gets.
            if not value or value in vocabulary:
                continue
            raise ClaimsFileError(
                f"unknown {field_name} '{value}' in claim '{claim.id}'; "
                f"valid values: {', '.join(sorted(vocabulary))}."
                + _did_you_mean(value, vocabulary),
            )


def _require_field_type(
    mapping: Mapping[str, Any], key: str, expected: type, described: str,
    claim_id: str,
) -> None:
    """Raise :class:`ClaimsFileError` when ``mapping[key]`` is present, not
    null and not of type ``expected`` (WI-tajup).

    THE SHAPES THIS CATCHES would each crash past the loader -- ``boundary:
    [net_send]`` and a list ``source_taint`` are unhashable, ``max_chains:
    five`` fails the ``<=`` -- into the CLI's internal-error net, which exits
    1, the code for ``violated``; a string ``must_not_exist`` would be read as
    a flag (``"no"`` is truthy). A ``bool`` is refused where an ``int`` is
    expected even though it is one in Python: ``max_chains: true`` is a typo,
    not a limit of 1. Null means "absent".
    """
    value = mapping.get(key)
    if value is None:
        return
    if isinstance(value, expected) and not (
        expected is int and isinstance(value, bool)
    ):
        return
    raise ClaimsFileError(
        f"'{key}' in claim '{claim_id}' must be {described}, got "
        f"{type(value).__name__}: {value!r}.",
    )


def _parse_claim(entry: object, index: int) -> Claim:
    """Validate and build one :class:`Claim` from a raw YAML entry.

    Enforces the per-entry half of the load gate: the entry must be a
    mapping with only allowed keys; ``constraint`` (if present) must be a
    mapping with only allowed keys; a present ``constraint.boundary`` must
    be in :data:`~hypergumbo_core.io_boundary.KNOWN_IO_BOUNDARIES`.
    """
    if not isinstance(entry, dict):
        raise ClaimsFileError(
            f"claim #{index + 1} must be a mapping, "
            f"got {type(entry).__name__}.",
        )
    # A claim's ``id`` and ``text`` must be strings: unchecked, ``id: 5``
    # would be emitted as an int ``claim_id`` in the JSON envelope (history:
    # WI-nidun). The id is checked before ``claim_id`` is built from it, so
    # its message names the claim by position.
    _require_field_type(entry, "id", str, "a string", f"#{index + 1}")
    claim_id = entry.get("id") or f"#{index + 1}"
    _require_field_type(entry, "text", str, "a string", claim_id)
    _reject_unknown_keys(
        entry.keys(), _ALLOWED_CLAIM_KEYS, where=f"claim '{claim_id}'",
    )

    constraint = entry.get("constraint")
    if constraint is None:
        constraint = {}
    if not isinstance(constraint, dict):
        raise ClaimsFileError(
            f"constraint in claim '{claim_id}' must be a mapping, "
            f"got {type(constraint).__name__}.",
        )
    _reject_unknown_keys(
        constraint.keys(),
        _ALLOWED_CONSTRAINT_KEYS,
        where=f"constraint in claim '{claim_id}'",
    )

    # Boundary-vocabulary check (INV-gobob / WI-ruzib). Validate against the
    # canonical universe, NOT the keys present in a given boundary map: a
    # repo with zero net_send chains must still accept a
    # ``must_not_exist: net_send`` claim and confirm it. An unknown value
    # here would otherwise make verify_claim's ``boundary_map.entries.get``
    # return None → chain_count 0 → silent "confirmed".
    _require_field_type(constraint, "boundary", str, "a string", claim_id)
    _require_field_type(
        constraint, "must_not_exist", bool, "true or false", claim_id)
    _require_field_type(constraint, "max_chains", int, "an integer", claim_id)
    max_chains = constraint.get("max_chains")
    if max_chains is not None and max_chains < 0:
        # A negative limit would read every boundary as violated, a chain
        # count of 0 included (history: WI-nidun).
        raise ClaimsFileError(
            f"'max_chains' in claim '{claim_id}' must be 0 or more, got "
            f"{max_chains}.",
        )
    boundary = constraint.get("boundary", "") or ""
    if boundary and boundary not in KNOWN_IO_BOUNDARIES:
        raise ClaimsFileError(
            f"unknown boundary '{boundary}' in claim '{claim_id}'; valid "
            f"boundaries: {', '.join(sorted(KNOWN_IO_BOUNDARIES))}."
            + _did_you_mean(boundary, KNOWN_IO_BOUNDARIES),
        )

    taint_flow = _parse_taint_flow(constraint.get("taint_flow"), claim_id)

    return Claim(
        id=entry.get("id", ""),
        text=entry.get("text", ""),
        constraint_boundary=boundary,
        constraint_must_not_exist=constraint.get("must_not_exist", False),
        constraint_max_chains=max_chains,
        constraint_taint_flow=taint_flow,
    )


def _validate_extra_catalogs(extras: object, path: Path) -> None:
    """Raise :class:`ClaimsFileError` if an ``extra_catalogs:`` block would be
    silently discarded (INV-sisod).

    THREE SHAPES, each of which would otherwise be discarded in silence and
    can turn a repository's ``violated`` (rc 1) into ``confirmed_with_caveats``
    (rc 3): an unknown sub-key, a scalar where a path list belongs, and a
    non-string entry inside the list. A declared catalogue path that does not
    exist already fails (``Taint catalog path not found``, rc 2); this checks
    that a declaration is UNDERSTOOD, not only that its file EXISTS.

    HERE RATHER THAN IN :func:`load_extra_catalog_paths`, whose parse stays
    lenient. This is where the other four allowlists run, and it runs FIRST on
    the same file (``commands/verify_claims.py`` calls :func:`load_claims` before
    :func:`load_extra_catalog_paths`).

    ``None`` is accepted for a sub-key, because ``sanitizers:`` with nothing
    after it is how a YAML author writes "none of these" and the loader reads
    it that way.
    """
    if extras is None:
        return
    if not isinstance(extras, dict):
        raise ClaimsFileError(
            f"'extra_catalogs:' must be a mapping of "
            f"{'/'.join(sorted(_ALLOWED_EXTRA_CATALOG_KEYS))} to path lists, "
            f"got {type(extras).__name__}: {path}",
        )
    _reject_unknown_keys(
        extras.keys(), _ALLOWED_EXTRA_CATALOG_KEYS, where="extra_catalogs",
    )
    for key, raw in extras.items():
        if raw is None:
            continue
        if not isinstance(raw, list):
            raise ClaimsFileError(
                f"'extra_catalogs.{key}:' must be a list of catalog paths, "
                f"got {type(raw).__name__}: {path}",
            )
        for index, entry in enumerate(raw):
            if not isinstance(entry, str):
                raise ClaimsFileError(
                    f"'extra_catalogs.{key}[{index}]' must be a path string, "
                    f"got {type(entry).__name__}: {path}",
                )


def load_claims(path: Path) -> list[Claim]:
    """Load and validate security claims from a YAML file.

    Validates the file before constructing any :class:`Claim` (the
    META-jurig ``load_claims`` gate), raising :class:`ClaimsFileError` on
    the first failure so a malformed or typo'd claims file errors loudly
    instead of tracebacking or silently producing a degraded verdict
    stream:

    1. **Readability / shape** (WI-fuhaf): ``path`` must be a file (not a
       directory), decode as UTF-8 text, and parse to a top-level mapping
       with a list-valued ``claims:`` key. An empty file, ``{}``,
       ``claims: []``, ``claims: null`` / ``~``, and an absent ``claims:``
       key all mean "no claims" and load to ``[]``. Such a file is well
       formed; refusing it is the command's decision, not the loader's:
       ``verify-claims`` exits 2 on it (WI-nidun).
    2. **YAML well-formedness** (INV-zurih): ``yaml.YAMLError`` is caught
       and re-raised naming the file and reason.
    3. **Field names** (WI-bopoz): every top-level, claim, constraint, and
       taint-flow key is checked against an allowlist with a did-you-mean
       hint.
    4. **Boundary vocabulary** (INV-gobob / WI-ruzib): a present
       ``constraint.boundary`` must be one of
       :data:`~hypergumbo_core.io_boundary.KNOWN_IO_BOUNDARIES`.

    Args:
        path: Path to the claims YAML file.

    Returns:
        List of Claim objects (possibly empty).

    Raises:
        ClaimsFileError: on any of the validation failures above.
    """
    if path.is_dir():
        raise ClaimsFileError(
            f"claims path is a directory, not a file: {path}",
        )
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ClaimsFileError(
            f"claims file is not valid UTF-8 text: {path}",
        ) from exc
    except OSError as exc:
        # Uncaught, a permission refusal would reach the CLI's internal-error
        # net, which exits 1 -- the code for ``violated`` (history: WI-tajup).
        raise ClaimsFileError(
            f"could not read claims file {path}: {exc.strerror or exc}",
        ) from exc
    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        raise ClaimsFileError(
            f"could not parse claims file {path}: {exc}",
        ) from exc

    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ClaimsFileError(
            f"claims file must have a top-level mapping with a 'claims:' key, "
            f"got {type(data).__name__}: {path}",
        )
    _reject_unknown_keys(
        data.keys(), _ALLOWED_TOP_LEVEL_KEYS, where="top-level",
    )
    _validate_extra_catalogs(data.get("extra_catalogs"), path)

    raw_claims = data.get("claims")
    if raw_claims is None:
        raw_claims = []
    if not isinstance(raw_claims, list):
        raise ClaimsFileError(
            f"'claims:' must be a list, got {type(raw_claims).__name__}: {path}",
        )

    return [_parse_claim(entry, index) for index, entry in enumerate(raw_claims)]


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


# Analyzer-produced call edge types used to decide per-language I/O coverage.
# A deliberately registry-clean subset of the edge types ``io_boundary``'s
# ``tag_io_boundaries`` scans (all relationship axis). It omits the
# bridge-family endpoint_shape values (``cgo_bridge``/``wasm_bridge``/...)
# that the tagger lists defensively: those fold into the canonical ``calls``
# relationship (edge_types.py), so a folded FFI edge is already counted via
# ``calls`` — and they are not relationship-axis edge types, so listing them
# here would (correctly) fail the ADR-0023 drift linter. The folded gRPC
# RPC-implementation edge (``implements`` + ``meta['protocol']='grpc'``,
# audit-findings 0016) is counted via the is_grpc_rpc_implementation predicate
# at the loop below, not membership. This set answers "did the analyzer extract
# call structure for this language", which is what the WI-kajil blindness
# signal needs.
_COVERAGE_CALL_EDGE_TYPES: frozenset[str] = frozenset({
    "calls",
    "imports",
    "module_attr_ref",
    "event_publishes",
})


#: How many uncatalogued modules to name in the reason string. A reason is read by
#: a human deciding whether to trust a verdict, so it names the libraries rather
#: than reporting a bare count — but a repo with 200 dependencies would otherwise
#: emit an unreadable wall, so the tail is summarised.
_MAX_REPORTED_UNCATALOGUED_MODULES = 5


def _render_capped_names(names: "Sequence[str]") -> str:
    """``a, b, c (+N more)`` — the one spelling of a capped disclosure list.

    Shared by every capped list (method-starved modules, opaque sites,
    uncatalogued modules, among others) so the cap arithmetic lives in one
    place: separate spellings of one disclosure drift the first time any is
    edited, and the cap itself is a single constant, so the rendering is too.
    """
    more = len(names) - _MAX_REPORTED_UNCATALOGUED_MODULES
    suffix = f" (+{more} more)" if more > 0 else ""
    return ", ".join(names[:_MAX_REPORTED_UNCATALOGUED_MODULES]) + suffix


def _rank_modules_for_disclosure(
    modules: "Iterable[str]", catalogs: dict[str, IoBoundaryCatalog],
) -> list[str]:
    """Third-party names first, alphabetical within each group (WI-fosir).

    WHY. A plain ``sorted()`` list capped at five lets alphabetically-early
    stdlib names deterministically evict third-party ones: a fixture importing
    ten stdlib modules plus one ``requests.post`` would read "(argparse,
    base64, collections, csv, dataclasses (+7 more))", with ``requests`` — the
    only module a reader can act on, and the one carrying the actual network
    risk — in the "+7 more".

    The uncatalogued-module gate's honesty rests on the reason string being
    ACTIONABLE (INV-buzab): disclosing the gap is not enough if the disclosure
    does not name what matters.

    WHY ``is_stdlib_module`` IS THE RIGHT PREDICATE HERE, THOUGH NOT FOR
    EXAMINATION. It answers RECOGNITION, not examination, and using it to
    decide whether a module was EXAMINED would let ``verify_claims`` confirm
    "never sends data over the network" for a program writing a secret into
    ``telnetlib`` (INV-buzab). Nothing of that kind is happening here: this is
    a DISPLAY ORDER. No verdict changes, the count is
    unchanged, and the full list stays in the caveat's machine surface. Its
    failure mode also points the right way — a stdlib module the recogniser has
    not enumerated sorts as third-party, and an unfamiliar name is precisely
    what a reader most needs to see.

    Asked of EVERY catalogue rather than a per-language one because the
    disclosure list is bare module names with no language attached. A name any
    catalogue recognises as stdlib is deprioritised, which for a mixed-language
    repo is the conservative direction: it can only push a name DOWN, and the
    names pushed down are ones some interpreter ships.
    """
    def _is_stdlib(module: str) -> bool:
        return any(cat.is_stdlib_module(module) for cat in catalogs.values())

    return sorted(modules, key=lambda m: (_is_stdlib(m), m))

#: Terminal id slots that mark a ``dst`` as leaving the repo. An external call is
#: the only thing that can BE an I/O primitive, so it is the only thing the catalog
#: is asked to adjudicate; an in-repo callee carries no catalog question.
#:
#: NOT A ``Symbol.kind`` SET, which is why it is not named one. The slot carries two
#: vocabularies: ``external_symbol`` is a registered ADR-0027 symbol kind (a minted
#: external node), while ``unresolved`` is the terminal token
#: :func:`ir.format_legacy_dst` hardcodes for an ``ExternalRef`` that never became a
#: node. Named as a kind set, it would (correctly) fail
#: ``check-symbol-kind-drift``, since ``unresolved`` is absent from the
#: registry. That one slot spells two vocabularies is a real
#: oddity (INV-kurup's family: identifier-bearing fields emitting non-canonical
#: formats from several paths); it is recorded here, not fixed here.
_EXTERNAL_DST_TERMINAL_SLOTS: frozenset[str] = frozenset({
    "external_symbol",
    "unresolved",
})

#: Edge types that are a CALL SITE the catalog could have classified.
#:
#: DELIBERATELY NOT :data:`_COVERAGE_CALL_EDGE_TYPES`, which answers a different
#: question ("did the analyzer extract call structure for this language") and
#: therefore includes ``imports``. An import performs no I/O — ``import
#: requests`` is not a network send, ``requests.get(...)`` is — so counting
#: import edges here reports every module a repo merely MENTIONS as an
#: unexamined I/O risk, and on a real repository those would be most of the
#: reported modules. ``instantiates`` IS included because a constructor
#: is a genuine classification opportunity — ``socket.socket()`` is a catalogued
#: primitive.
#: The ``calls`` + ``instantiates`` half is the CALL FAMILY and is read from
#: the registry rather than restated (INV-lalad), so this set and
#: ``taint.TAINT_CALL_EDGE_TYPES`` agree by construction instead of by
#: coincidence. ``module_attr_ref`` stays an explicit local addition — it is an
#: attribute READ, not an invocation, so it is not a call-family member.
_CALL_SITE_EDGE_TYPES: frozenset[str] = call_family_edge_types() | frozenset({
    "module_attr_ref",
})


def _edge_dst_ref(edge: dict[str, Any]) -> Any:
    """The serialized edge's structured external target, or ``None``.

    A serialized edge can carry a richer ``dst_ref`` beside the colon-packed
    dst (WI-tihup), and the tagger prefers it. The gate must prefer it too or
    the two disagree about which module a call names — which is the whole
    failure this reuse exists to prevent. Imported lazily because ``ir`` is heavy and only this path needs it.
    """
    raw = edge.get("dst_ref")
    if not raw:
        return None
    from .ir import ExternalRef

    return ExternalRef.from_dict(raw)


def _external_call_sites(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> Iterator[tuple[dict[str, Any], str, IoBoundaryCatalog]]:
    """Every call site this analysis made into an EXTERNAL, catalogued-language target.

    THE ONE DEFINITION OF THE POPULATION the coverage checks adjudicate, yielding
    ``(edge, dst, catalog)``, shared by every consumer
    (:func:`_opaque_launch_sites` among them). Sharing the predicate is not
    enough; the ITERATION has to be shared too: two callers sharing
    ``classify_call`` but running it over DIFFERENT populations disagree — e.g.
    a gate counting ``instantiates`` call sites the tagger cannot tag
    (INV-motos).

    Three filters, each load-bearing:

    * ``_CALL_SITE_EDGE_TYPES`` — a call site the catalog could have classified,
      deliberately excluding ``imports`` (see that constant).
    * the five-slot id shape with an EXTERNAL terminal slot — a first-party
      callee's I/O was examined on its own edges, not here.
    * a catalog for the language — with none there is no adjudication to
      attempt, and the language is caught earlier by the INV-dabov check in
      :func:`compute_boundary_coverage`, which is derived rather than passed in
      precisely so this skip cannot fail open.
    """
    for edge in raw_edges:
        if edge.get("type") not in _CALL_SITE_EDGE_TYPES:
            continue
        dst = edge.get("dst", "")
        parts = dst.split(":")
        # lang:module:span:name:kind — a well-formed id has all five.
        if len(parts) < 5 or parts[-1] not in _EXTERNAL_DST_TERMINAL_SLOTS:
            continue
        catalog = catalogs.get(parts[0])
        if catalog is None:
            continue
        yield edge, dst, catalog


def _launch_site_name(edge: dict[str, Any], dst: str) -> str:
    """``module.name`` for a launch, spelled the way the catalogue branch spells it.

    Both branches of :func:`_opaque_launch_sites` feed one disclosure string, so
    they have to agree: the catalogue branch joins ``primitive.module`` and
    ``primitive.name``, and a bash launch of ``curl`` reads ``curl.curl`` from
    either side.

    ``dst_ref`` IS PREFERRED FOR THE SAME REASON :func:`_edge_dst_ref` EXISTS —
    the tagger reads the structured target, so a gate reading the slots
    instead is how the two come to disagree about what a call names. The slot
    fallback is not defensive padding: bash, which always sets ``dst_ref``,
    stamps a boundary, but the stamp is a producer contract that another
    producer may satisfy without one, and a five-slot id is guaranteed here because
    :func:`_external_call_sites` already rejected anything shorter.
    """
    ref = _edge_dst_ref(edge)
    if ref is not None:
        return _join_site_name(ref.module_path, ref.name)
    # SLOTS VIA THE CHOKEPOINTS (INV-divuf): ``parts[1]``/``parts[3]`` assume
    # a colon-free path AND name, and neither holds — an objc selector makes
    # ``parts[3]`` a truncation and a rust ``std::io`` makes ``parts[1]`` one.
    return _join_site_name(symbol_path_slot(dst), symbol_name_slot(dst))


def _join_site_name(module_path: str, name: str) -> str:
    """Join the two slots, collapsing the case where they are the same thing.

    INV-hosul. For a bash launch BOTH SLOTS HOLD THE COMMAND, so a plain dot
    join renders ``curl.curl`` — and when the command is a path rather than a
    bare name, ``./scripts/auto-pr../scripts/auto-pr``, which reads as a
    corrupted string rather than as a repetition.

    THIS IS A LEGIBILITY DEFECT WITH A CORRECTNESS CONSEQUENCE. ADR-0016 §4
    lets an opaque-launch verdict be QUALIFIED rather than withheld precisely
    because the caveat names the sites a reader can go and check; a name they
    cannot match against anything in their repo removes the thing that earned
    the qualification while keeping the qualification.

    Collapsing is done HERE, in the shared spelling helper, rather than in
    either caller: both branches of :func:`_opaque_launch_sites` feed one
    disclosure string and must agree, which is the whole reason
    :func:`_launch_site_name` exists. Collapsing in one branch only would
    reintroduce that disagreement.
    """
    parts = [part for part in (module_path, name) if part]
    if len(parts) == 2 and parts[0] == parts[1]:
        return parts[0]
    return ".".join(parts)


def _is_producer_stamped_launch(edge: dict[str, Any]) -> bool:
    """Did the ANALYZER itself declare this edge a launch? (INV-vokog)

    ONE HOME FOR ONE FACT. Two functions need this answer —
    :func:`_opaque_launch_sites` and :func:`_adjudicate_external_modules` — and
    if either skipped it, the same edge would be reported as a NAMED opaque
    door by one and as an UNEXAMINED module by the other. Those are
    contradictory findings about one call, and the contradiction is
    load-bearing — ``qualifying_only = not unknown`` would let a launch
    withhold the very verdict it triggered, making ADR-0016 §4's fourth
    verdict unreachable in any repo containing a shell script.

    THE STAMP IS THE ONLY EVIDENCE THESE EDGES WILL EVER CARRY. ADR-0016 rules
    out a bash io_primitives catalogue, so ``classify_call`` returns ``None``
    for ``curl`` / ``git`` / ``rm`` forever; asking the catalogue about them is
    asking the wrong oracle. A catalogue row can also classify a launch without
    describing it (``curl -> net_send`` is right about the send and silent about
    ``-o``), which is why the producer is asked FIRST in both consumers rather
    than as a fallback.

    Kept a predicate rather than folded into :func:`_external_call_sites`
    because the two consumers do OPPOSITE things with the answer — one collects
    the edge, the other skips it — so a filter at the source would have to be
    duplicated with inverted senses, which is the drift this exists to stop.
    """
    return any(b in PRODUCER_OPAQUE_BOUNDARIES for b in boundaries_of(edge.get("meta")))


def _opaque_launch_sites(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> list[str]:
    """Call sites where control leaves this process for a program we cannot see.

    INV-gahuz. The catalogue classifies these calls CORRECTLY — ``subprocess.run``
    really is a subprocess primitive — and that is exactly why, left alone, they
    would read as examined negatives: :func:`_adjudicate_external_modules`
    permits any call ``classify_call`` matches, which is right for every
    boundary that names a KNOWN surface and wrong for the one that names
    OPACITY. See :data:`~hypergumbo_core.io_boundary.OPAQUE_BOUNDARIES` for why
    ``subprocess`` is the only such boundary a catalog can declare.

    Without this, ``subprocess.run(["curl", "-o", "/etc/cron.d/pwned", URL])``
    would confirm both a ``fs_write`` and a ``net_send`` ``must_not_exist``
    claim, while ``open(f, "w")`` and ``socket.send`` controls are
    ``violated``.

    TWO CHANNELS, ONE QUESTION (INV-larol). A catalogue is not the only thing
    that knows a call is a launch. The bash analyzer stamps
    ``meta.io_boundary = "command_launch"`` on an external-command edge because
    bash's catalogue covers only the shell's own redirections and ADR-0016 rules
    out cataloguing external commands, so
    that stamp is the ONLY evidence of opacity those edges will ever carry, and
    consulting the catalogue alone would leave it unread. The producer stamp is
    therefore checked FIRST, before ``classify_call``: a catalogue row can
    classify a launch without describing it — ``curl -> net_send`` is right
    about the send and silent about the ``-o`` file write — and matching it
    would make the call an examined negative for every other boundary. For a
    script whose only command is ``curl -o /etc/cron.d/pwned <url>``, claim
    "never writes to the host filesystem", a six-line ``curl -> net_send``
    ``bash.yaml`` would otherwise turn ``inconclusive`` into ``confirmed``: the
    BOUNDARY CHOICE, not the analyzer's sight, would decide the verdict.

    Returns the QUALIFIED PRIMITIVE NAMES (``subprocess.run``), not the modules.
    A module name would be actively misleading here: the blocker is not that
    ``subprocess`` is uncatalogued — it is fully catalogued — but that this
    particular call hands control to something outside the analysis. Naming the
    call is also what makes the disclosure checkable against the source.
    """
    sites: set[str] = set()
    for edge, dst, catalog in _external_call_sites(raw_edges, catalogs):
        # THE PRODUCER CHANNEL, CHECKED BEFORE ``classify_call`` (INV-larol).
        # A catalogue row can CLASSIFY a launch without DESCRIBING it: a
        # ``curl -> net_send`` row is right about the send and silent about the
        # ``-o`` file write, and matching it would make the call an examined
        # negative for every other boundary. Asking the producer first means a
        # launch keeps its opacity no matter what a catalogue says about it, which is the difference between opacity being
        # structural and opacity being a favour the catalogue chooses to do.
        if _is_producer_stamped_launch(edge):
            sites.add(_launch_site_name(edge, dst))
            continue
        primitive = classify_call(
            catalogs, dst, edge.get("meta"), dst_ref=_edge_dst_ref(edge),
        )
        if primitive is None:
            continue
        # ASKED OF THE CATALOGUE, NOT OF THE RETURNED BOUNDARY. ``classify_call``
        # yields ONE primitive, so a call catalogued under two boundaries is
        # reported under whichever row wins — and ``primitive.boundary in
        # OPAQUE_BOUNDARIES`` therefore misses a launch whose other row is
        # found first (a registry parity test pins this, e.g. for Scala); see
        # ``declares_opaque_crossing``.
        if not catalog.declares_opaque_crossing(primitive.module, primitive.name):
            continue
        # Joined rather than branched on a missing module: no shipped catalogue
        # has a moduleless subprocess row, so an ``if primitive.module`` branch
        # would be dead code dressed as caution.
        sites.add(".".join(part for part in (primitive.module, primitive.name) if part))
    return sorted(sites)


def deferred_crossing_sites(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> dict[str, list[str]]:
    """Call sites that DEFER a crossing, grouped by the boundary they shadow.

    ADR-0049 ruling 2 clause 3. A deferred crossing opens, registers, subscribes
    to, schedules or defers a crossing whose data arrives in a scope the call
    does not name — a server launch, a route registration, a callback
    subscription. The call is catalogued and therefore EXAMINED (INV-buzab), so
    without this signal a retagged launch would count as an examined negative
    and ``verify-claims`` would return a green tick over live ingress — the
    inbound twin of the outbound shape in ADR-0016's table, where cataloguing
    ``curl`` as ``net_send`` moves a cron-dropper claim from ``inconclusive``
    to ``confirmed``.

    ASKED OF THE CATALOGUE, NOT OF THE RETURNED BOUNDARY, exactly as
    :func:`_opaque_launch_sites` is. ``classify_call`` yields ONE primitive, so
    otherwise a row-order accident would decide whether a call is seen as
    deferring.

    Returns qualified primitive names rather than modules, for the same reason
    the opacity sibling does: the blocker is not that the module is uncatalogued
    — it is fully catalogued — but that THIS call hands arrival to somewhere
    else, and naming the call is what makes the disclosure checkable against the
    source.
    """
    grouped: dict[str, set[str]] = {}
    for edge, dst, catalog in _external_call_sites(raw_edges, catalogs):
        primitive = classify_call(
            catalogs, dst, edge.get("meta"), dst_ref=_edge_dst_ref(edge),
        )
        if primitive is None:
            continue
        shadowed = catalog.deferred_crossings(primitive.module, primitive.name)
        if not shadowed:
            continue
        site = ".".join(
            part for part in (primitive.module, primitive.name) if part
        )
        for boundary in shadowed:
            grouped.setdefault(boundary, set()).add(site)
    return {k: sorted(v) for k, v in sorted(grouped.items())}


def analysis_fidelity(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> dict[str, list[str]]:
    """Language -> the pass IDs that produced the CALL edges, sorted.

    THE RAW MATERIAL IS ``Edge.origin``, a list of pass IDs;
    ``Edge.__post_init__`` HARD-RAISES on an empty one, so every edge in a
    well-formed map can say which pass made it.

    CALL EDGES ONLY. A ``contains`` edge from the containment linker says
    nothing about the fidelity of the call structure a boundary verdict rests
    on, and including it would let an infrastructure pass dilute the answer.

    AN EDGE WITH NO ORIGIN IS REPORTED AS ``unattributed`` RATHER THAN DROPPED.
    Dropping it would let a verdict claim a fidelity for edges that never
    declared one — the failure mode this whole field exists to remove.

    Two entries for one language is the NORMAL case, not an anomaly: ADR-0012's
    multi-fidelity design is COEXISTENCE, so a Rust run with the SCIP backend
    on carries tree-sitter and scip edges side by side.
    """
    by_language: dict[str, set[str]] = {}
    for edge in raw_edges:
        if edge.get("type") not in _CALL_SITE_EDGE_TYPES:
            continue
        language = str(edge.get("dst", "")).split(":")[0]
        if language not in catalogs:
            continue
        origin = edge.get("origin") or []
        if isinstance(origin, str):
            origin = [origin] if origin else []
        by_language.setdefault(language, set()).update(
            origin or ["unattributed"],
        )
    return {lang: sorted(ids) for lang, ids in sorted(by_language.items())}


def passes_that_ran(raw_edges: list[dict[str, Any]]) -> set[str]:
    """Every pass ID that stamped ANY edge in this run.

    DELIBERATELY NOT :func:`analysis_fidelity`. A backend can RUN and
    contribute no CALL edges: with rust-analyzer enabled on a crate, the SCIP
    pass can emit ``references`` and ``contains`` edges and no external
    ``calls``, so the call-edge fidelity map correctly reads
    ``{"rust": ["rust"]}`` — and a "was NOT used" caveat keyed on that map
    would tell the reader to enable a backend that is already on, a false
    sentence, which is the one thing this whole disclosure exists to prevent.

    So the two questions are answered from two populations: what produced the
    CALL STRUCTURE the verdict rests on (call edges only), and whether a pass
    ran at all (every edge).
    """
    seen: set[str] = set()
    for edge in raw_edges:
        origin = edge.get("origin") or []
        if isinstance(origin, str):
            origin = [origin] if origin else []
        seen.update(origin)
    return seen


def _higher_fidelity_caveat(entries: dict[str, str]) -> dict[str, Any]:
    """The one place the unused-backend disclosure is built.

    NAMES THE BACKEND, because the action the reader can take is to turn that
    specific thing on, and a caveat that does not say what to enable is a
    complaint rather than a disclosure.
    """
    parts = [f"{lang} ({backend})" for lang, backend in sorted(entries.items())]
    return {
        "kind": CAVEAT_HIGHER_FIDELITY_AVAILABLE,
        "entries": sorted(entries),
        "detail": (
            "A higher-fidelity analyzer for this repository is installed on "
            "this machine and was NOT used, so the verdict rests on the "
            "built-in parser's view of call structure rather than on resolved "
            "types: " + ", ".join(parts) + ". Enabling it resolves receivers "
            "this verdict had to disclose it could not type."
        ),
    }


def _read_key(edge: dict[str, Any]) -> tuple[str, int] | None:
    """The ``(src, line)`` a scoped attribute read is identified by, or None.

    ``module_attr_ref`` ONLY. The multi-proposal emission is specific to
    ``emit_module_attribute_refs(scoped_path=True)``; a call edge carries one
    proposal per call, so widening this would suppress genuine siblings for no
    gain (INV-hukuf).
    """
    if edge.get("type") != "module_attr_ref":
        return None
    src = edge.get("src")
    line = edge.get("line")
    if not isinstance(src, str) or not isinstance(line, int):
        return None
    return (src, line)


def _same_reference(a: str, b: str) -> bool:
    """Are two scoped-path MODULE slots alternative splits of ONE reference?

    THE PREFIX TEST, and it is what keeps this from over-suppressing. Two
    DISTINCT scoped reads can sit on one line — ``f(a::B, c::D)`` — and a rule
    keyed on ``(src, line)`` alone would let ``a::B`` matching vouch for
    ``c::D``, silently removing a real uncatalogued module. The proposals of one
    read are not merely co-located, they are NESTED: the emitter walks the same
    path left-recursively, so every proposal's module slot is a component-prefix
    of the deepest one (``std`` / ``std::env`` / ``std::env::consts``). Two
    unrelated reads are not — ``std::fs`` and ``std::env`` share ``std`` and
    neither is a prefix of the other, so only the shared shallow proposal is
    suppressed, and it is a parse candidate of the read that matched.

    THE MODULE SLOT, NOT THE NAME SLOT, and the difference is not cosmetic. On
    the analyzer's own edges the name slot carries the whole path
    (``std::env::consts::OS``); by the time the coverage gate runs, the
    boundary-id remap (WI-pubiv) has rewritten it to the BARE LEAF (``OS`` /
    ``consts`` / ``env``) — exactly the shape where a prefix test finds
    nothing, so a name-slot test would be inert.

    Separators are folded first because the id slot and the catalogue disagree
    about them by language (``::`` in rust, ``.`` in python), and comparison is
    COMPONENT-WISE so ``std.envy`` is not a prefix of ``std.env.consts``.
    """
    pa = normalize_module_separators(a).split(".")
    pb = normalize_module_separators(b).split(".")
    shorter, longer = (pa, pb) if len(pa) <= len(pb) else (pb, pa)
    return longer[: len(shorter)] == shorter


def _classified_scoped_reads(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> dict[tuple[str, int], list[str]]:
    """``(src, line)`` → the name slots of the proposals that DID classify.

    One pass, so the per-edge check below is a lookup rather than a rescan of
    every sibling for every edge.
    """
    from .taint import _module_from_symbol_path

    out: dict[tuple[str, int], list[str]] = {}
    for edge, dst, _catalog in _external_call_sites(raw_edges, catalogs):
        key = _read_key(edge)
        if key is None:
            continue
        if classify_call(catalogs, dst, edge.get("meta"),
                         dst_ref=_edge_dst_ref(edge)):
            out.setdefault(key, []).append(_module_from_symbol_path(dst))
    return out


def _is_sibling_of_examined_read(
    edge: dict[str, Any],
    dst: str,
    examined_reads: dict[tuple[str, int], list[str]],
) -> bool:
    """Is this unmatched proposal an alternative parse of a read that matched?"""
    from .taint import _module_from_symbol_path

    key = _read_key(edge)
    if key is None:
        return False
    module = _module_from_symbol_path(dst)
    return bool(module) and any(
        _same_reference(module, matched)
        for matched in examined_reads.get(key, ())
    )


def load_bearing_grants(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
    first_party_packages: frozenset[str] = frozenset(),
) -> dict[str, list[str]]:
    """Language -> modules a completeness grant declared examined for THIS run.

    WI-lavut. The ``vouched`` set of :func:`_adjudicate_external_modules`, the
    coverage gate's own walk -- one iteration, one predicate -- so it holds the
    modules the gate let through at ``if slot.all_enumerated``. A grant that no call reached is not
    load-bearing and is not listed; a call a row classified was examined by the
    row and is not listed either.
    """
    vouched = _adjudicate_external_modules(
        raw_edges, catalogs, first_party_packages,
    ).vouched
    return {lang: sorted(mods) for lang, mods in sorted(vouched.items()) if mods}


def untraced_vouched_grants(
    load_bearing: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    """The load-bearing grants an OVERLAY made, not the built-in catalogue.

    WI-pogar / ADR-0016 §7. Every load-bearing grant vouches for a module whose
    source this analysis did not read -- the gate only ever adjudicates calls
    into external stubs. A grant in the built-in catalogue is hypergumbo's own
    dated audit of a RUNTIME module (that catalogue is stdlib-scoped by
    policy); a grant only an overlay makes is someone's vouch for code that was
    never traced -- typically a dependency, since "overlays are where
    third-party modules go" (ADR-0016 Context). Such a grant may still
    confirm, and the verdict must say the source behind it was not traced. This is the set that sentence names.

    Asked of the built-in catalogue ALONE (``include_defaults=False``): a
    community overlay may not declare ``module_completeness`` at all, and a
    user overlay is precisely what is being separated out.
    """
    from .io_boundary import load_catalog

    out: dict[str, list[str]] = {}
    for lang, modules in sorted(load_bearing.items()):
        builtin = load_catalog(lang, include_defaults=False)
        vouched = sorted(
            m for m in modules if not builtin.module_io_is_enumerated(m)
        )
        if vouched:
            out[lang] = vouched
    return out


def ecosystem_stamp_lookup(
    nodes: Iterable[Mapping[str, Any]],
) -> "Callable[[str], Optional[str]]":
    """``dst id -> meta.ecosystem`` over a map's nodes, for the untraced clause.

    The boundary-node stamp (``"stdlib"`` / ``"third_party"``, ADR-0041 §3)
    is the one answer to "is this module a dependency": it is what
    io-boundaries groups its untraced modules by, and it carries the
    manifest fallback (a ``go.mod`` / ``package.json`` declaration) that
    :func:`io_boundary.module_ecosystem` alone cannot see (WI-tobit).
    """
    stamps = {
        str(n.get("id")): (n.get("meta") or {}).get("ecosystem") for n in nodes
    }
    return stamps.get


class _ExternalAdjudication(NamedTuple):
    """The populations of :func:`_adjudicate_external_modules`, by name.

    A tuple so production can unpack them in one statement; named so a
    caller after one set reads ``.unknown`` rather than an index.
    ``unvouched_only`` is the subset of ``unknown`` every call into which a
    COMMUNITY row classified (ADR-0047): a row named it, and the row is one
    hypergumbo does not vouch for, so the call is still unexamined. The
    rest of ``unknown`` is where no row classifies a call at all. Two
    different errands, so the reason names them apart (WI-tobit).
    """

    unknown: set[str]
    vouched: dict[str, set[str]]
    evaluations: set[str]
    untraced: set[str]
    unvouched_only: set[str]


def _adjudicate_external_modules(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
    first_party_packages: frozenset[str] = frozenset(),
    ecosystem_of: "Callable[[str], Optional[str]] | None" = None,
) -> _ExternalAdjudication:
    """``(unknown, vouched, evaluations, untraced, unvouched_only)`` over one walk of the external call sites.

    ``unknown`` is the coverage gate: the external modules this analysis called
    into and cannot adjudicate. The paragraphs from THE PERMITTING CASE on
    are its predicate and the residuals it leaves open.

    ``vouched`` (WI-lavut) is the complementary set, the modules a completeness
    grant let through, read by :func:`load_bearing_grants`. It shares this
    iteration because two walks sharing ``classify_call`` but not the iteration
    is INV-motos's shape (two callers, one predicate, different populations),
    so the split point is inside the loop, not beside it.

    ``untraced`` (WI-pogar) is the subset of ``unknown`` that is a
    DEPENDENCY: UNTRACED DEPENDENCY SOURCE, whose I/O is unknown because it was
    never read (ADR-0016 §7). It only ever changes wording -- every member is
    already in ``unknown`` and already withholds the verdict. "Is M a
    dependency" has one answer, the call's dst node's ``meta.ecosystem`` stamp
    (``ecosystem_of``, :func:`ecosystem_stamp_lookup`), which io-boundaries'
    untraced disclosure reads too: it carries the manifest fallback, so a Go or
    JavaScript dependency the manifest declares is named here as there
    (WI-tobit). With no stamp (no nodes, or an unstamped node) it falls back
    to :func:`io_boundary.module_ecosystem` under the call's own catalogue,
    which is ``None`` for a language that enumerates no standard library.

    ``evaluations`` (INV-dudal) is the third population of the same walk: call
    sites that are EXACTLY a shipped non-I/O taint sink (``eval``,
    ``document.write``) in a module no grant enumerates. They are examined --
    the catalogue says what they are -- and opaque: what the evaluated code or
    written markup goes on to do is not in the edge set. They come back as site
    names for the opaque-site channel, never as modules.

    THE PERMITTING CASE IS ENUMERATED, NOT THE BLOCKING ONE. A module supports
    a clean verdict when this catalogue has ENUMERATED its I/O surface —
    :meth:`IoBoundaryCatalog.module_io_is_enumerated`, a dated per-module audit
    recorded in ``module_completeness``. Everything else is a module
    where "no ``net_send`` chains" means "none I could see". A denylist of
    known-risky libraries would fail open on the first library nobody had
    thought of (``requests``, say).

    TWO WEAKER TESTS FAIL OPEN, and neither is used (INV-buzab, INV-zubuh):

    - ``is_stdlib_module(module)`` — name recognition against
      ``sys.stdlib_module_names``. ``telnetlib``, ``ssl`` and ``ctypes`` carry
      no catalogue row, so all three would confirm "never sends data over the
      network" for programs that respectively open a telnet session, wrap a
      socket, and shell out through ``ctypes.CDLL("libc.so.6").system``.
    - row presence (``module == p.module or p.module.startswith(module + ".")``)
      — boundary-blind and surface-blind. ``os`` has many rows, so ``os`` would
      count as covered for EVERY boundary kind, including the I/O functions
      never enumerated: ``os.open`` + ``os.write`` would confirm "never writes
      to the host filesystem", and ``os.sendfile`` the network claim.

    THE STRICT DIRECTION IS AFFORDABLE BECAUSE IT CANNOT SUPPRESS A DETECTION.
    ``verify_claim`` returns ``violated`` outside the ``coverage.complete``
    branch, so coverage gates only the all-clear. A repository with
    uncatalogued third-party modules gets ``inconclusive`` regardless.
    The cost falls on programs with no unadjudicable third-party module at
    all, which is precisely the population a false confirm endangers.

    SCOPE — the residual this deliberately leaves open. Only a dst that NAMES a
    module is counted. The bare ``external`` placeholder
    (``python:external:0-0:get:unresolved``, an untyped receiver) names none, so
    it is skipped: it is the largest edge population in a Python repo, it
    identifies no library to report, and counting it would downgrade nearly every
    repo to ``inconclusive`` while telling the reader nothing about what went
    unexamined. That population is the receiver-typing gap (INV-linub L3) and is
    tracked there, not laundered through this gate; ``complete`` stays ``True``
    over it, pinned by ``test_untyped_receiver_population_is_the_disclosed_residual``.

    THE SKIP DOES NOT LEAVE UNTYPED-RECEIVER I/O SILENT (INV-fibis).
    :func:`untyped_receiver_sites` takes the same population this skip drops
    and asks the narrower question this one cannot — is the CALLEE a method
    the catalogue declares for the boundary under claim — and the answer
    QUALIFIES a clean verdict (``CAVEAT_UNTYPED_RECEIVER``) rather than
    withholding it. So a repo reaching its I/O only through untyped receivers
    gets a qualified verdict, not a bare confirm.

    SECOND RESIDUAL. A language with no I/O catalogue is skipped here (the
    ``catalog is None`` skip in :func:`_external_call_sites`), and the
    ``cmd_verify_claims`` supported set (``languages & set(catalogs)``) does
    not include it either. It is caught instead by the uncatalogued-language
    gate in :func:`_call_production_coverage`, which is derived from the
    languages that emitted call edges rather than passed in (INV-dabov).
    """
    # REUSED, NOT REIMPLEMENTED. Symbol-id module extraction has several homes
    # with different mechanisms (WI-ribuz). ``_module_from_symbol_path`` is the
    # one written for exactly this comparison — an external dst's module
    # against a catalog entry's declared module (WI-damir) — including the
    # ``""``-for-placeholder contract this function's residual depends on.
    # Imported inside the function because ``taint`` is heavy and only this
    # one path needs it.
    from .io_boundary import ECOSYSTEM_THIRD_PARTY, module_ecosystem
    from .taint import _module_from_symbol_path, shipped_non_boundary_sink_sites

    analyzed = analyzed_modules(edge.get("src", "") for edge in raw_edges)
    examined_reads = _classified_scoped_reads(raw_edges, catalogs)
    sink_sites = shipped_non_boundary_sink_sites()
    unknown: set[str] = set()
    vouched: dict[str, set[str]] = {}
    evaluations: set[str] = set()
    untraced: set[str] = set()

    # Per module: did some call into it match NO row, and did some call into
    # it match only a community row. ``unvouched_only`` is the second minus
    # the first.
    no_row: set[str] = set()
    community_row: set[str] = set()

    def _unknown(
        name: str, catalog: IoBoundaryCatalog, dst: str, *, community: bool,
    ) -> None:
        unknown.add(name)
        (community_row if community else no_row).add(name)
        stamp = ecosystem_of(dst) if ecosystem_of is not None else None
        if (stamp or module_ecosystem(catalog, name)) == ECOSYSTEM_THIRD_PARTY:
            untraced.add(name)
    for edge, dst, catalog in _external_call_sites(raw_edges, catalogs):
        # The module the EDGE states first: a C / C++ call's headers are on its
        # dst_ref, its external node is the name's (INV-mujov, ruling C4).
        module = _module_from_symbol_path(dst, edge.get("dst_ref"))
        if not module:
            continue  # the placeholder — the disclosed residual above
        # (0) A LAUNCH IS AN EXAMINED CALL, NOT A BLIND ONE (INV-vokog). We
        # know exactly what this call is and where control went; that it cannot
        # be followed further is reported through the caveat channel built for
        # it (CAVEAT_OPAQUE_BOUNDARY), by NAME, checkable against the source.
        # Counting it here as well would say the opposite about the same edge
        # — and because ``qualifying_only`` is ``not unknown``, a launch would
        # withhold the qualified verdict it had just earned, making rc 3
        # unreachable in any repo containing a shell script (the dead end
        # ADR-0016 §4 exists to prevent).
        #
        # ASKED FIRST, mirroring :func:`_opaque_launch_sites`, so the two
        # consumers walk the channels in the same order. The python path does
        # not depend on this only because ``subprocess.run`` carries a row that
        # step (1) matches — an accident a catalogue edit could remove, so it
        # is pinned by ``test_the_python_path_was_immune_only_by_luck``.
        if _is_producer_stamped_launch(edge):
            continue
        # (1) A CALL THE CATALOGUE CLASSIFIED WAS EXAMINED. That is what
        # examination IS, and it is asked through the same function the tagger
        # uses, so the gate cannot call a site unexamined that the tagging pass
        # just tagged. Answering this per-MODULE instead would be wrong: a
        # fixture calling ``json.dump(obj, fh)`` would print "calls into 2
        # module(s) with no I/O catalog coverage (builtins, json)" directly
        # above "2 fs_write chain(s) found" — through those very modules.
        _hit = classify_call(catalogs, dst, edge.get("meta"),
                             dst_ref=_edge_dst_ref(edge))
        if _hit is not None and not _hit.unvouched:
            continue
        # AN UNVOUCHED ROW DOES NOT EXAMINE (ADR-0047). A shipped community
        # row makes third-party egress VISIBLE — that direction only ever adds
        # findings — but it must not license the all-clear, because INV-buzab
        # makes "the catalogue classified this call" mean "this call was
        # examined", and these rows are neither vouched for nor a complete
        # enumeration of the module (a default overlay is FORBIDDEN from
        # declaring module_completeness). Without this the community
        # ``requests.post`` row would turn "never writes to the host
        # filesystem" from inconclusive into CONFIRMED for every repository
        # that uses requests, on the strength of rows describing only its
        # network surface — INV-zubuh's "presence of SOME rows must not vouch
        # for the rest".
        # (1b) A SIBLING PARSE OF A READ THAT DID CLASSIFY IS NOT A SECOND
        # MODULE (INV-hukuf). ``analyze/base.py``'s scoped-path emitter cannot know
        # where the module ends and the attribute begins — ``std::env::consts::OS``
        # is module ``std::env`` with attribute ``consts::OS`` OR module
        # ``std::env::consts`` with attribute ``OS`` — so it emits one edge per
        # nesting depth and lets the catalogue pick. That is right FOR MATCHING
        # and a category error for COVERAGE ACCOUNTING: at most one proposal per
        # read can ever match, so every genuine N-deep read would contribute
        # N-1 entries naming modules nothing ever called into — e.g. a crate
        # whose only scoped read is ``std::env::consts::OS`` reporting ``std``
        # and ``std.env.consts`` as unclassified beside the ``std.env`` that
        # matched. THE GATE MUST COUNT REFERENCES, NOT PARSE CANDIDATES.
        if _is_sibling_of_examined_read(edge, dst, examined_reads):
            continue
        # (2) AN UNMATCHED CALL IS AN EXAMINED NEGATIVE ONLY OVER AN ENUMERATED
        # MODULE. This is the smaller, honest remainder of the question. Two
        # adjacent questions are NOT asked, and there is no fallback to
        # either: ``is_stdlib_module`` (does the interpreter ship this name —
        # INV-buzab) and row PRESENCE (did I catalogue ANY primitive here —
        # INV-zubuh). Each would permit a real exfiltration into a
        # ``confirmed`` verdict.
        # A DISJUNCTIVE SLOT IS EXPANDED HERE TOO, AND THE DIRECTION IS THE
        # OPPOSITE OF THE CLASSIFICATION PATH'S (INV-zimud).
        #
        # ``cpp.py`` sets an unresolved call's module slot to the comma-joined
        # list of every ``#include`` in the file, and says so in its own
        # comment: "downstream consumers may split the module_hint on commas".
        # ``io_boundary`` splits it to CLASSIFY, and this gate must split it
        # too: the whole joined string handed to ``module_io_is_enumerated`` is
        # a synthetic pseudo-module no ``module_completeness`` entry can ever
        # match, which would make every C++ call site with more than one system
        # include PERMANENTLY unexaminable, not merely unexamined. Such slots
        # are common in C++ (WI-lutuh).
        #
        # ALL, NOT ANY. Classification asks "does any spelling name a
        # primitive" and an ANY answer is a positive claim. This gate asks "was
        # the surface this call could have come from enumerated", and a
        # non-match is informative ONLY if every possible home was enumerated —
        # one unenumerated disjunct leaves the call genuinely unexamined. ANY
        # here would let a single enumerated header vouch for a file that also
        # includes twenty that are not, which is the fail-open direction this
        # gate exists to refuse.
        #
        # AND THE UNKNOWN IS REPORTED PER DISJUNCT, not as the joined string.
        # ``string,sys/socket.h,ws2tcpip.h`` names nothing a reader can act on;
        # ``sys/socket`` does. The rule is io_boundary's
        # ``unenumerated_disjuncts``, which io-boundaries' external_potential
        # bucket asks too, so the two name one call's modules alike (WI-tobit).
        # A producer's statement that the slot names a type, and where it is
        # defined (ADR-0016 §7): a grant on that owner vouches for it.
        type_owner = (edge.get("meta") or {}).get("slot_type_owner")
        slot = unenumerated_disjuncts(catalog, module, type_owner=type_owner)
        if slot.all_enumerated:
            # WI-lavut: a grant just declared this call an examined negative.
            # Record the GRANT that did it, under the catalogue's own language
            # (an alias resolves to its target here, as it does for the rows;
            # a type slot names its owner's grant).
            owner = type_owner if len(slot.disjuncts) == 1 else None
            for spellings in slot.disjuncts:
                matched = next(
                    (g for s in spellings
                     if (g := catalog.vouching_grant(s, type_owner=owner)) is not None),
                    spellings[-1],
                )
                vouched.setdefault(catalog.language, set()).add(matched)
            continue
        if len(slot.disjuncts) > 1:
            for spellings in slot.unenumerated:
                _unknown(spellings[-1], catalog, dst,
                         community=_hit is not None)
            continue
        # (3) A SHIPPED NON-I/O SINK IS AN EXAMINED CALL, AND AN OPAQUE ONE
        # (INV-dudal). ``taint_sinks/`` (ADR-0060) rows ``eval``,
        # ``window.eval``, ``document.write`` and ``document.writeln``, and by
        # that ADR's own rule no I/O row ever names them -- so step (1) can
        # never match them, and without this step each call would make
        # ``eval`` / ``window`` / ``document`` a module "the I/O catalog could
        # not classify", withholding every clean verdict in any repo that
        # calls one.
        #
        # NOT AN EXAMINED NEGATIVE. The call crosses no boundary of its own,
        # but it hands data to the engine as CODE or MARKUP, and what that does
        # -- a ``fetch`` inside the evaluated string, an ``<img src>`` the
        # parser requests -- is in no edge. That is a launch's shape: we know
        # exactly what the call is and cannot see what it starts. So it is
        # reported the way a launch is, as a NAMED OPAQUE SITE, which
        # qualifies a clean verdict and never makes one plain.
        #
        # EXACT, PER CALL. The (language, module slot, name) must be a shipped
        # BUILT-IN row; the module is not marked examined (``document.
        # getElementById`` still withholds, INV-zubuh: row presence is not
        # enumeration). AFTER the enumeration test, so a module a grant
        # already covers keeps its grant's answer -- Python's ``builtins.eval``
        # is enumerated (INV-bofab) and never reaches this step. BEFORE the
        # first-party tests, because an exact row hit is stronger evidence than
        # a stem collision with a file named ``document.js``.
        evaluation = _non_boundary_sink_site(edge, dst, sink_sites)
        if evaluation is not None:
            evaluations.add(evaluation)
            continue
        # AN UNRESOLVED FIRST-PARTY CALLEE IS NOT A CATALOG GAP. Its source was
        # read, so whatever I/O it performs was examined on its own edges — it
        # is not a leaf this analysis cannot see past. Counting it would send a
        # repo with no third-party dependency at all to ``inconclusive`` on one
        # unresolved internal call.
        #
        # Three mechanisms answer it, in io_boundary's
        # ``is_first_party_module`` (WI-tobit), which io-boundaries asks too
        # for its ``untraced_modules["first_party"]`` group:
        #  * the path-derived test (source this analysis read);
        #  * A MODULE THE LANGUAGE ITSELF MARKS AS FIRST-PARTY (INV-juvul):
        #    ``analyzed`` is built from SRC FILE PATHS — bellman yields
        #    ``src.gadgets.boolean`` — while the callee slot carries a RESERVED
        #    KEYWORD (``crate::``, ``super::``) or a RELATIVE PATH
        #    (``../post``), which no suffix matching bridges. The importing
        #    file goes with it, so a relative path that climbs out of the
        #    analysed root is not taken for the repo's own;
        #  * A MODULE THIS REPOSITORY PUBLISHES UNDER ITS OWN NAME (INV-vivok),
        #    asked last because it is the only one needing a fact from outside
        #    the edge set — the name comes from a manifest, threaded in by the
        #    caller. Empty by default, so a caller that does not supply it gets
        #    only the two edge-derived tests.
        # Because ``qualifying_only`` is ``not unknown``, a handful of such
        # modules alone would withhold every claim in a repository.
        if is_first_party_module(
            dst.split(":", 1)[0], module,
            importer=symbol_path_slot(edge.get("src", "")),
            analyzed=analyzed, packages=first_party_packages,
        ):
            continue
        _unknown(module, catalog, dst, community=_hit is not None)
    return _ExternalAdjudication(
        unknown, vouched, evaluations, untraced, community_row - no_row,
    )


def _non_boundary_sink_site(
    edge: dict[str, Any],
    dst: str,
    sink_sites: Mapping[str, AbstractSet[tuple[str, str]]],
) -> str | None:
    """The site name if this CALL is exactly a shipped non-I/O sink, else None.

    Read off ``dst_ref`` first and the id slots second, for the reason
    :func:`_launch_site_name` gives. A CALL only: an attribute read of
    ``document.write`` passes the function as a value and evaluates nothing at
    that site, so it stays with the module question (and its slot spells the
    name ``document.write`` anyway, which no row matches).
    """
    if edge.get("type") not in call_family_edge_types():
        return None
    rows = sink_sites.get(dst.split(":", 1)[0])
    if not rows:
        return None
    ref = _edge_dst_ref(edge)
    if ref is not None:
        module, name = ref.module_path, ref.name
    else:
        module, name = symbol_path_slot(dst), symbol_name_slot(dst)
    if (module, name) not in rows:
        return None
    return _join_site_name(module, name)


def _evaluation_site_spellings() -> dict[str, str]:
    """Each shipped evaluation site's ``sink_primitives`` spelling -> its site name.

    A finding names its sinks ``module.name`` (``taint._qualify``) while the
    opaque-site list joins the slots with :func:`_join_site_name`, which
    collapses a repeated slot (``eval.eval`` -> ``eval``).
    """
    from .taint import _qualify, shipped_non_boundary_sink_sites

    return {
        _qualify(module, name): _join_site_name(module, name)
        for rows in shipped_non_boundary_sink_sites().values()
        for module, name in rows
    }


def _evaluation_site_names() -> frozenset[str]:
    """Every site name :func:`_non_boundary_sink_site` can return.

    The opaque-site channel carries launches and evaluations in ONE list,
    because both are total opacity and every consumer of that list (both claim
    arms, the scoped taint blindness, the caveat merge) already handles it; a
    second list would be a second plumbing to keep in step. The sentence is
    the only thing that differs, and this is how the renderer tells them apart.
    A bash ``eval`` launch spelled the same way is evaluated code too, so the
    one collision the names allow describes it correctly.
    """
    from .taint import shipped_non_boundary_sink_sites

    return frozenset(
        _join_site_name(module, name)
        for rows in shipped_non_boundary_sink_sites().values()
        for module, name in rows
    )


def untyped_receiver_sites(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> dict[str, list[str]]:
    """Call sites reaching a catalogued METHOD through a receiver of unknown type,
    grouped by the boundary that method is catalogued for (INV-fibis).

    THE RESIDUAL :func:`_adjudicate_external_modules` DOCUMENTS, ANSWERED AT A
    DIFFERENT LAYER. That function counts only a dst that NAMES a module, so the
    bare placeholder ``python:external:0-0:sendall:external_symbol`` is skipped —
    correctly, because it identifies no library to report and is the largest edge
    population in a Python repo, so counting it as an uncatalogued module sends
    nearly every repo to ``inconclusive`` while saying nothing. Nothing here
    changes that: coverage stays ``complete``. What this adds is the ability to
    QUALIFY a clean verdict instead of leaving it silent.

    KEYED BY BOUNDARY BECAUSE THE SCOPING IS THE WHOLE DESIGN. A downgrade on
    the unscoped version of this signal is refused — on an ordinary Python
    repository every boundary would downgrade, because the catalogued method names include ``close`` /
    ``get`` / ``read`` / ``write`` / ``send``. Returning a MAP rather than a
    flat list is what makes the scope structural: a caller that forgets to
    scope gets a dict, not a wrong answer. An unrelated dict ``.get``,
    catalogued under ``db_read``, cannot reach a ``net_send`` claim through
    this shape.

    THREE FILTERS, EACH LOAD-BEARING:

    * **the placeholder**, asked through ``_module_from_symbol_path`` — the same
      predicate :func:`_adjudicate_external_modules` uses for the complementary
      half of the same population, so the two cannot come to disagree about which
      edges name a module (WI-ribuz).
    * **``call_construct == "method"``**, the producer's own statement that a
      RECEIVER was there. Without it the disclosure would claim a receiver on
      evidence that never mentioned one, and a bare ``open()`` would be reported
      as an untyped receiver.
    * **method-KIND catalogue rows**. A function-kind primitive is not reached
      through a receiver at all, so matching one would make the sentence false.

    Every boundary a name is catalogued under is reported, not the first: an
    unknown-typed receiver is unknown for all of them, and reporting only one
    would be row-order masking (INV-zumin).
    """
    grouped: dict[str, set[str]] = {}
    for _lang, name, site, catalog in _untyped_receiver_call_sites(
        raw_edges, catalogs,
    ):
        for boundary in {
            p.boundary for p in catalog.lookup_all(name)
            if reached_through_an_instance(p.kind) and p.name == name
        }:
            grouped.setdefault(boundary, set()).add(site)
    return {b: sorted(sites) for b, sites in sorted(grouped.items())}


def untyped_receiver_known_collisions(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> frozenset[str]:
    """The untyped-receiver call sites whose method name is a KNOWN COLLISION.

    WI-jiful. "Known" is the catalogue's own ``ambiguous_names`` -- the
    hand-maintained list of short names that collide with common non-I/O
    methods (``str.replace``, ``dict.get``). It is the SAME set the row choice
    consults: io-boundaries hands ``catalog.ambiguous_names`` to
    :func:`io_boundary.gate_named_entry`, and taint carries the same per-language
    set onto its catalogue (WI-razol). Asked of the catalogue the site's own
    language loaded, through the ONE walk both arms share
    (:func:`_untyped_receiver_call_sites`), so the marked set is always a subset
    of the sites either arm discloses.

    Labels, not names: ``write`` can be a collision in one language's catalogue
    and not in another's, and a site label belongs to exactly one language.
    """
    return frozenset(
        site
        for _lang, name, site, catalog in _untyped_receiver_call_sites(
            raw_edges, catalogs,
        )
        if name in catalog.ambiguous_names
    )


def _untyped_receiver_call_sites(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> Iterator[tuple[str, str, str, IoBoundaryCatalog]]:
    """Every call through a receiver the analysis could not type, as
    ``(language, method name, site label, that language's I/O catalog)``.

    THE ONE DEFINITION OF "UNTYPED RECEIVER", shared by the boundary arm
    (:func:`untyped_receiver_sites`) and the taint arm
    (:func:`untyped_receiver_sink_zones`), for the reason
    :func:`_external_call_sites` gives one layer down (INV-motos): sharing a
    PREDICATE is not enough when the two callers can still walk different
    populations, and two hand-maintained copies of this walk would let the
    arms disagree about the same call (INV-nuhun).

    THREE FILTERS, EACH LOAD-BEARING (documented at length on
    :func:`untyped_receiver_sites`):

    * **the placeholder**, asked through ``_module_from_symbol_path`` — the same
      predicate :func:`_adjudicate_external_modules` uses for the complementary
      half of the same population, so the two cannot come to disagree about which
      edges name a module.
    * **``call_construct == "method"``**, the producer's own statement that a
      RECEIVER was there. Without it a bare ``open()`` would be reported as an
      untyped receiver.
    * **the launch exclusion** — a launch is an EXAMINED call, reported by NAME
      through ``CAVEAT_OPAQUE_BOUNDARY``; saying "and its receiver was untyped"
      about the same edge is a second, contradictory statement about one call.

    What each caller then does with ``name`` differs, and that difference is the
    point: the boundary arm asks its I/O catalog which BOUNDARIES declare that
    method, the taint arm asks the SINK catalog which ZONES do. Neither question
    can be answered from the other's vocabulary without assuming every taint sink
    is an I/O primitive — true of the shipped catalogue by construction, enforced
    nowhere, and false the moment a repository passes ``--taint-sinks``.
    """
    from .taint import _module_from_symbol_path

    for edge, dst, catalog in _external_call_sites(raw_edges, catalogs):
        if _module_from_symbol_path(dst):
            continue  # a named module — adjudicated by the coverage gate
        meta = edge.get("meta") or {}
        if not is_method_call_at_some_site(meta):
            continue
        # A LAUNCH IS AN EXAMINED CALL (INV-vokog), reported by NAME through
        # CAVEAT_OPAQUE_BOUNDARY. Saying "and its receiver was untyped" about the
        # same edge is a second, contradictory statement about one call — the
        # disagreement that would make rc 3 unreachable. Asked in the same
        # position as the other consumer asks it.
        if _is_producer_stamped_launch(edge):
            continue
        yield (dst.split(":")[0], symbol_name_slot(dst),
               _call_site_label(edge), catalog)


def accessor_name_receiver_sites(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> dict[str, list[str]]:
    """Call sites reaching a catalogued METHOD through a receiver typed from a
    relation-accessor NAME, grouped by the boundary that method is catalogued
    for. The complement of :func:`untyped_receiver_sites`.

    THE TWO POPULATIONS ARE DISJOINT BY CONSTRUCTION, which is the point. A
    receiver typed by name has a NAMED module in its ``dst``, so
    :func:`_untyped_receiver_call_sites` skips it at its first filter -- it is
    not untyped. Without this function those sites simply disappear from the
    disclosure, and the clean verdict gets quieter every time the analyzer gets
    better at guessing. Same three filters as the sibling, for the same reasons:
    the producer's own ``call_construct == "method"`` (a protocol edge asserts no
    receiver), method-KIND catalogue rows only (a function-kind primitive is not
    reached through a receiver at all), and every boundary a name is catalogued
    under rather than the first (INV-zumin's row-order masking).

    KEYED BY BOUNDARY because an unscoped version is useless: the catalogued
    method names include ``get`` /
    ``read`` / ``close``, so an unscoped signal downgrades every boundary on
    every repo and says nothing.

    EVERY BOUNDARY THE NAME IS CATALOGUED UNDER -- NOT THE ONE THE ``dst`` NAMES,
    AND THIS IS THE CRUX. It is tempting to scope the lookup to the module in
    the ``dst`` (``django.db.models``), since unlike an untyped receiver this
    edge does name one. That would be exactly wrong, and it would also make this
    disclosure unreachable: a ``db_read`` claim is VIOLATED by the very chain
    that would qualify it, so the caveat could never fire and would be a
    disclosure nothing reads.

    The module in the ``dst`` is the INFERENCE, and the inference is the thing
    that might be wrong -- that is the whole reason this caveat exists. If the
    name-typing is mistaken, ``thing.seats`` is not a Django manager at all: it
    could be a dict, where ``.get`` is no I/O, or a ``requests.Session``, where
    ``.get`` is a ``net_send``. So a clean ``net_send`` verdict is qualified by
    these sites precisely BECAUSE the analysis believes they are ORM reads and
    could be believing it wrongly. Scoping to the believed module would assume
    the answer.
    """
    grouped: dict[str, set[str]] = {}
    for edge, dst, catalog in _external_call_sites(raw_edges, catalogs):
        meta = edge.get("meta") or {}
        if meta.get("resolution_quality") != "accessor_name":
            continue
        if not is_method_call_at_some_site(meta):
            continue
        name = symbol_name_slot(dst)
        for boundary in {
            pr.boundary for pr in catalog.lookup_all(name)
            if reached_through_an_instance(pr.kind) and pr.name == name
        }:
            grouped.setdefault(boundary, set()).add(_call_site_label(edge))
    return {b: sorted(sites) for b, sites in sorted(grouped.items())}


def untyped_receiver_sink_zones(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
    sinks_by_language: Mapping[str, Sequence[Any]],
) -> dict[str, list[str]]:
    """Call sites reaching a catalogued taint SINK through a receiver of unknown
    type, grouped by the sink's ZONE (INV-nuhun).

    The taint arm's counterpart to :func:`untyped_receiver_sites`, and keyed by
    zone for the identical reason that one is keyed by boundary: the scoping is
    the whole design. The reason an unscoped downgrade is refused applies here
    unchanged — the catalogued method names include ``close`` / ``get`` /
    ``read`` / ``write`` / ``send``, so an unrelated dict ``.get`` must not be
    able to qualify a ``network`` verdict. Returning a MAP rather than a flat
    list is what makes that structural.

    ASKED OF THE SINK CATALOGUE, NOT MAPPED FROM BOUNDARIES. Inverting the
    boundary map through ``AUTO_SINK_ZONE_MAP`` would miss every sink with no
    I/O row: ADR-0060 ships some (``code_execution``, ``dom_injection``) in
    ``taint_sinks/``, and a repository that declares its own sink via
    ``--taint-sinks`` can name a method the I/O catalogue has never heard of.
    Inverting the map would silently disclose nothing about either.
    Under-reporting a caveat is a quieter failure than a false ``confirmed``,
    but it is the same species — asserting a completeness that was never
    established.

    ``sinks_by_language`` is the same per-language sink list the propagation ran
    with, so a language whose sinks were never loaded cannot acquire a disclosure
    about sinks that played no part in its verdict.
    """
    grouped: dict[str, set[str]] = {}
    for lang, name, site, _catalog in _untyped_receiver_call_sites(
        raw_edges, catalogs,
    ):
        for sink in sinks_by_language.get(lang) or ():
            # METHOD-KIND ONLY, asked of the SINK's own ``kind``. A function-kind
            # sink is not reached through a receiver at all, so claiming its
            # receiver was untyped would make the sentence false on its own
            # evidence — the same rule the boundary arm applies to ``IoPrimitive``.
            if reached_through_an_instance(sink.kind) and sink.name == name:
                grouped.setdefault(sink.zone, set()).add(site)
    return {z: sorted(sites) for z, sites in sorted(grouped.items())}


def unknown_receiver_scope(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> tuple[int, int, list[str]]:
    """``(untyped sites, method call sites, distinct method names)`` for the whole
    analysis — the population :func:`untyped_receiver_sites` scopes down from.

    SAME NUMERATOR PREDICATES, DELIBERATELY, MINUS THE CATALOGUE-NAME FILTER.
    The bare placeholder (``_module_from_symbol_path`` finds no module), the
    producer's own ``call_construct == "method"`` statement that a receiver was
    there, and the launch exclusion (a launch is an EXAMINED call, reported by
    name through ``CAVEAT_OPAQUE_BOUNDARY``; saying "and its receiver was
    untyped" about the same edge would be a contradictory second statement
    about one call). Dropping only the method-KIND row match is the whole
    difference, and it is what lets this count I/O verbs the catalogue does
    not name (see :data:`CAVEAT_UNKNOWN_RECEIVER_SCOPE`).

    THE DENOMINATOR IS COMMENSURABLE WITH THE NUMERATOR BY CONSTRUCTION: both
    count method-construct call sites in a language that HAS a catalogue, so a
    polyglot repo cannot dilute the ratio with calls nothing could have
    adjudicated anyway. A resolved in-repo callee counts in the denominator and
    not the numerator, which is correct — resolving it IS typing its receiver.

    ONLY AS COMMENSURABLE AS THE PRODUCERS' STAMP (WI-fuvaj). A call with no
    receiver that a producer stamps ``method`` fills the denominator and can
    never reach the numerator, which UNDERSTATES the untyped share. Go's
    package-qualified calls (``fmt.Println``, INV-tanom) and Java's statics
    (``Files.readAllBytes``, ``System.getenv``, WI-fuvaj) are not stamped that
    way; other producers are not audited here.
    """
    from .taint import _module_from_symbol_path

    total = 0
    sites = 0
    names: set[str] = set()
    for edge in raw_edges:
        if edge.get("type") not in _CALL_SITE_EDGE_TYPES:
            continue
        if not is_method_call_at_some_site(edge.get("meta")):
            continue
        dst = edge.get("dst", "")
        parts = dst.split(":")
        if len(parts) < 5 or catalogs.get(parts[0]) is None:
            continue
        total += 1
        if parts[-1] not in _EXTERNAL_DST_TERMINAL_SLOTS:
            continue
        if _module_from_symbol_path(dst):
            continue
        if _is_producer_stamped_launch(edge):
            continue
        sites += 1
        # THE NAME THE READER IS SHOWN (WI-nakut, INV-divuf). Read from the
        # LOSSLESS home, never re-derived from the id — the id's name slot is
        # lossy by ADR-0036 Ruling 1, and for an objc selector it is the empty
        # string, which would render "distinct method(s): .".
        names.add(_callee_name(edge))
    return sites, total, sorted(names)


def _names_type(module: str, types: Mapping[str, Any]) -> Optional[str]:
    """The type in ``types`` that an external target's module slot spells.

    The slot is the receiver's type as the analyzer wrote it. python, java,
    kotlin, swift, objc and rust write the row's value itself
    (``io.StringIO``, ``zq::Sock``); go writes the type under its package's
    import path (``example.com/zz.Conn`` for a row that says ``zz.Conn``).
    """
    if module in types:
        return module
    return next((t for t in types if module.endswith("/" + t)), None)


def community_typed_receiver_scope(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> tuple[int, int, list[str], list[str]]:
    """``(sites, method call sites, distinct method names, community files)``
    for receivers holding a type a community library-signature row gives.

    THE COMPLEMENT OF :func:`unknown_receiver_scope` FOR ONE CAUSE. A typed
    receiver has a module in its target, so that function skips the site; a
    community row is one way a receiver comes to be typed, and the one way
    nobody vouches for. Same denominator as that function, for the same
    reason: method-construct call sites in a language that has a catalogue.

    The types come from :func:`library_signatures.community_result_types`,
    read once per language of the run, and only for a language that has a
    method call on an external target at all.
    """
    from .ir import symbol_path_slot
    from .library_signatures import community_result_types

    types_of: dict[str, dict[str, tuple[Path, ...]]] = {}
    total = 0
    sites = 0
    names: set[str] = set()
    files: set[str] = set()
    for edge in raw_edges:
        if edge.get("type") not in _CALL_SITE_EDGE_TYPES:
            continue
        if not is_method_call_at_some_site(edge.get("meta")):
            continue
        dst = edge.get("dst", "")
        parts = dst.split(":")
        if len(parts) < 5 or catalogs.get(parts[0]) is None:
            continue
        total += 1
        if parts[-1] not in _EXTERNAL_DST_TERMINAL_SLOTS:
            continue
        lang = parts[0]
        if lang not in types_of:
            types_of[lang] = community_result_types(lang)
        named = _names_type(symbol_path_slot(dst), types_of[lang])
        if named is None:
            continue
        sites += 1
        names.add(_callee_name(edge))
        files.update(str(path) for path in types_of[lang][named])
    return sites, total, sorted(names), sorted(files)


def accessor_name_receiver_scope(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> tuple[int, int]:
    """``(accessor-name-typed sites, method call sites)`` for the whole analysis.

    THE SECOND CONSUMER OF ``resolution_quality="accessor_name"``, and the one
    that makes the first ACTIONABLE. The boundary-scoped caveat says WHICH calls
    rest on a name; this says HOW MUCH of the analysis does. "17 sites" is a
    number nobody can act on; "17 of 4,206 method-call receivers" tells a reader
    whether this verdict leans on the inference or merely touches it.

    THE DENOMINATOR IS COMMENSURABLE WITH THE NUMERATOR BY CONSTRUCTION, exactly
    as :func:`unknown_receiver_scope`'s is: both count method-construct call
    sites in a language that HAS a catalogue, so a polyglot repo cannot dilute
    the ratio with calls nothing could have adjudicated. A bare ``open()``
    counts in neither -- it asserts no receiver.
    """
    total = 0
    sites = 0
    for edge in raw_edges:
        if edge.get("type") not in _CALL_SITE_EDGE_TYPES:
            continue
        meta = edge.get("meta") or {}
        if not is_method_call_at_some_site(meta):
            continue
        parts = edge.get("dst", "").split(":")
        if len(parts) < 5 or catalogs.get(parts[0]) is None:
            continue
        total += 1
        if meta.get("resolution_quality") == "accessor_name":
            sites += 1
    return sites, total


def _callee_name(edge: dict[str, Any]) -> str:
    """The callee's name at FULL FIDELITY — the one home, read once.

    ADR-0036 Ruling 1 makes the id's name slot deliberately lossy and says in
    as many words that "Consumers that need the exact name MUST read
    ``Symbol.name``, never re-derive it from the ID." Re-deriving it cannot
    work for both disclosure sites below: an Objective-C selector ENDS in a
    colon, so the id's second-to-last token is the EMPTY STRING and the caveat
    would render "distinct method(s): ." (WI-nakut, INV-divuf).

    ``meta['callee_name']`` is the lossless home ``make_unresolved_edge``
    stamps on every unresolved-external edge. The id remains the FALLBACK,
    deliberately: not every producer routes through that factory, and a
    disclosure path is the wrong place to raise. It is read through
    :func:`ir.symbol_name_slot` rather than positionally so the fallback is at
    least span-anchored.

    ONE FUNCTION because the two call sites are a PAIR — ``_site_method``
    parses ``_call_site_label``'s output back out — and two homes for one read
    is how they drift apart (LIVE.md rule 7).
    """
    return callee_name_of(
        str(edge.get("dst", "")),
        meta=edge.get("meta"),
        dst_ref_name=(edge.get("dst_ref") or {}).get("name"),
    )


def _call_site_label(edge: dict[str, Any]) -> str:
    """``path:line name()`` — where the reader looks, not what the analysis knew.

    The RECEIVER's type is the unknown; the call site is known exactly, so the
    disclosure names a location a reader can open. The opaque caveat can name a
    qualified primitive (``subprocess.run``) because it resolved one; here there
    is no module to qualify with, which is the whole point, so a count or a bare
    method name would be an unactionable disclosure.

    The line is omitted rather than faked when the producer did not stamp one —
    ``svc.py sendall()`` still points at a file.

    THE ``src`` IS NORMALLY AN IN-REPO SYMBOL AND SO NORMALLY A REAL PATH, but
    not always: an external symbol's path slot reads ``<external>``, producing a
    label like ``<external>:75 count()`` that a reader cannot open. It is rare,
    and it is disclosed rather than dropped: special-casing a rare label buys
    nothing, and dropping sites is the under-disclosure direction this whole
    caveat exists to close.

    READ BACK BY :func:`_site_method`, WHICH IS WHY THE NAME IS LAST. The two are
    a pair and live together deliberately: ``_merge_caveat`` re-renders a widened
    caveat from the merged ENTRY STRINGS alone, so the label format has to be
    invertible far enough to recover the method, and a format whose writer and
    reader sat in different places would drift on the first edit to either.
    """
    path = _symbol_path_slot(edge.get("src", ""))
    # Same source as ``unknown_receiver_scope``'s, and these two are a pair
    # (``_site_method`` reads this label back), so they must agree (INV-divuf).
    name = _callee_name(edge)
    line = edge.get("line")
    where = f"{path}:{line}" if line else path
    return f"{where} {name}()"


def _site_method(label: str) -> str:
    """``sendall()`` out of ``svc.py:10 sendall()`` — the inverse of
    :func:`_call_site_label`, to the extent the caveat prose needs one.

    RIGHT-ANCHORED, and that is the whole correctness argument: a METHOD name
    contains no space, so the last space-separated token is always the method
    however odd the path is — including a path with a space in it, and including
    the colon-bearing path slot ADR-0036 (D1a) permits (``dart:io``). Splitting
    on the FIRST space would break on the first file name with a space.
    """
    return label.rsplit(" ", 1)[-1]


#: Edge types that count as a repo genuinely CALLING into a module, for the
#: method-starvation check. Deliberately excludes ``imports``: ``import
#: java.io.File`` performs no I/O and an unused import must not be read as
#: evidence that the analyzer went blind. The Kotlin case this check exists for
#: is caught anyway, because its evidence is a CALL edge (the constructor).
_STARVATION_CALL_EDGE_TYPES: frozenset[str] = frozenset({"calls"})


def method_starved_modules(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
) -> list[str]:
    """External modules this analysis called into but could never have adjudicated.

    THE SINGLE ANSWER to "is this language's catalogued I/O structurally
    invisible", consumed by :func:`compute_boundary_coverage` so the boundary
    gate and the taint gate share one rule rather than growing a second copy.

    WHAT IT ASKS, AND WHAT IT DOES NOT. A row's kind says how the primitive is
    reached from its own module (ADR-0059), and it is NOT what makes an edge
    match. An edge whose module slot names the row's module is matched by NAME:
    ``lookup_with_module``'s module filter never reads the kind. Kind is read
    only on the no-context path (``gate_named_entry``, where a method row
    cannot match at all) and by the INV-nizom arm on a slot that names several
    owners. So it is NOT true that only a METHOD-construct call edge can match
    a method-keyed entry (INV-zikab).

    So the question here is a PROXY. Did the analyzer emit, for a module that
    has instance-method rows, the calls those rows describe? A module counts as
    examined when some call edge into it carries a construct that reaches a
    kind the module declares (route 1, through the declared crosswalk
    :func:`hypergumbo_core.call_constructs.reached_row_kind`), or names one of
    its function-kind rows (route 2). The blind-analyzer case fails both: a
    repo that reaches ``java.io.File`` only through its constructor, with no
    method call edge emitted (WI-nasuf), was never looked at.

    The proxy is loose in one direction, stated so it is not mistaken for more.
    One method-stamped edge satisfies route 1 for the WHOLE module, even an
    edge to a method the catalogue does not row: an uncatalogued
    ``Process.exitValue`` can keep ``scala.sys.process.Process`` from starving
    while ``Process(cmd)`` itself classifies as nothing, unless the name the
    analyzer emits is rowed (WI-narij).

    WHY NOT THE SIMPLER PREDICATES (``scripts/measure-blind-language-signal.py``
    compares them):

    * "did the language emit ANY call edge"; a Kotlin repo that writes a
      socket payload to disk emits a few and passes.
    * "count only non-first-party dsts" does not discriminate at all, because
      :func:`is_first_party_callable_dst` requires an ABSOLUTE path slot and
      Kotlin's intra-repo dsts are relative.
    * "did the language emit any method-construct edge" catches the Kotlin case
      but also downgrades a pure-computation Python repo that simply calls
      nothing external — conflating "cannot see this language" with "this repo
      has no external calls". That blanket downgrade would make ``confirmed``
      unreachable, so the check is anchored on modules the repo ACTUALLY
      CALLS.

    Returns the sorted module names, so the caller can name them in a reason a
    human can act on rather than reporting a bare "coverage incomplete".
    """
    # THE DECLARED KINDS PER MODULE, not just "is it method-keyed" (INV-soval).
    # A module can legitimately declare BOTH — ``std::fs::File`` carries the
    # associated functions ``open`` / ``create`` and the methods ``metadata`` /
    # ``sync_all`` / the ``lock`` family. The question below is whether the
    # catalogue was handed a call shape it could match, and that is answered
    # per KIND; keying satisfaction on ``method`` alone would make a mixed
    # module unsatisfiable by a function-construct call the catalogue matched
    # exactly.
    #
    # Keyed by the CATALOGUE (its identity: an alias key shares its target's
    # object), because the catalogue that speaks for a call is the callee's
    # (:func:`io_boundary.catalog_for_call`, the tagger's own answer), not the
    # caller's language (WI-tobit).
    module_kinds: dict[int, dict[str, set[str]]] = {}
    # The FUNCTION-kind names per module. A call to one of these is matchable by
    # the catalogue whatever the construct stamp says — see the satisfaction
    # test below for why that second route is needed at all.
    module_function_names: dict[int, dict[str, set[str]]] = {}
    for catalog in catalogs.values():
        kinds: dict[str, set[str]] = {}
        fnames: dict[str, set[str]] = {}
        for prim in catalog.primitives:
            kinds.setdefault(prim.module, set()).add(prim.kind)
            if called_on_a_named_owner(prim.kind):
                fnames.setdefault(prim.module, set()).add(prim.name)
        module_kinds[id(catalog)] = kinds
        module_function_names[id(catalog)] = fnames
    method_modules: dict[int, set[str]] = {
        key: {m for m, k in kinds.items()
              if any(reached_through_an_instance(x) for x in k)}
        for key, kinds in module_kinds.items()
    }
    # ABSTAIN FOR ANY LANGUAGE THAT DOES NOT POPULATE ``call_construct`` IN THIS
    # RUN. For an analyzer that stamps nothing, the field carries no
    # information, so "no method call landed in this module" is absence of
    # evidence, not evidence of blindness — and reporting it as blindness would
    # downgrade every repo in that language, the blanket-downgrade failure mode
    # this check is built to avoid. ``None`` (could not check) is not ``empty``
    # (checked, found none). js_ts stamps ``method`` on its untyped-receiver
    # placeholders and ``assignment`` on a handler registration (WI-nasuf,
    # WI-dosuh), so a JS repo that emits either is checked, not abstained on.
    # The abstention is per language and per run.
    languages_with_construct_evidence: set[str] = {
        edge.get("src", "").split(":", 1)[0]
        for edge in raw_edges
        if any(site_constructs(edge.get("meta"))) and ":" in edge.get("src", "")
    }
    called: set[str] = set()
    satisfied: set[str] = set()
    for edge in raw_edges:
        if edge.get("type", "") not in _STARVATION_CALL_EDGE_TYPES:
            continue
        src = edge.get("src", "")
        if ":" not in src:
            continue
        language = src.split(":", 1)[0]
        if language not in languages_with_construct_evidence:
            continue
        # Whether the analyzer stamps constructs is the CALLER's analyzer's
        # property (above); which rows the call could match is the callee's
        # catalogue's. The slot the analyzer emitted is the module, unless
        # the FFI redirect says it names none (a cgo ``go:C:`` call).
        dst = edge.get("dst", "")
        callee_catalog, hint = catalog_for_call(catalogs, dst)
        if callee_catalog is None or hint is None:
            continue
        modules = method_modules[id(callee_catalog)]
        if not modules:
            continue
        module = symbol_path_slot(dst)
        if not module or module not in modules:
            continue
        called.add(module)
        # SATISFIED WHEN THE CONSTRUCT REACHES A KIND THE MODULE DECLARES, not
        # only on ``method``. A function-construct call into a module that
        # declares function-kind primitives IS something the catalogue can
        # match, so the analysis DID look — whether it then matched a specific
        # NAME is the uncatalogued-module gate's job, one rung further down.
        #
        # THE CONSTRUCT IS TRANSLATED, NOT COMPARED (WI-dapap). ``call_construct``
        # and ``IoPrimitive.kind`` are two axes, and testing the first for
        # membership in the second's value set works only where the tokens
        # coincide. ``ws.onmessage = h`` (construct ``assignment``) reaches the
        # METHOD row ``WebSocket.onmessage`` and classifies ``net_recv``, yet a
        # raw test would report ``WebSocket`` starved in the same run (WI-zohuk).
        # ``reached_row_kind`` is the declared crosswalk; an undeclared construct
        # and ``constructor`` map to None and satisfy nothing here.
        #
        # A module declaring ONLY methods still cannot be satisfied by a
        # function-construct call, because "function" is not among its kinds.
        # That is the blind-analyzer case (java.io.File, java.net.Socket) and
        # the INV-nular miskinding case, and both still starve.
        # Per call site: the edge is satisfied when any site it stands for is.
        reached_kinds = {reached_row_kind(c) for c in site_constructs(edge.get("meta"))} - {None}
        if reached_kinds & module_kinds[id(callee_catalog)].get(module, set()):
            satisfied.add(module)
            continue
        # SECOND ROUTE: THE CALLED NAME MATCHES A FUNCTION-KIND PRIMITIVE.
        #
        # Needed because ``call_construct`` IS NOT STAMPED ON AN ASSOCIATED-
        # FUNCTION CALL TO AN EXTERNAL TYPE. In Rust every edge into
        # ``std::fs::File`` / ``std::process::Command`` / ``std::path::Path``
        # carries ``call_construct: None``, while the rust analyzer stamps it
        # on many other edges. So a construct-only test cannot see that
        # ``File::open`` — catalogued, and matched perfectly by the
        # classification path — was called at all.
        #
        # THE NAME IS THE EVIDENCE THAT SURVIVES AN UNSTAMPED EDGE, and it
        # discriminates exactly where construct cannot: ``Command::new`` matches a function-kind row (so the
        # catalogue could match it, and the module must not be called
        # invisible), while ``Path::new`` does not — ``Path::new`` performs no
        # I/O and is correctly absent — and neither does Kotlin/Scala's
        # ``java.io.File`` CONSTRUCTOR, which is the blind-language signal this
        # predicate exists for. Both of those still starve.
        if symbol_name_slot(dst) in (
            module_function_names[id(callee_catalog)].get(module, frozenset())
        ):
            satisfied.add(module)
    return sorted(called - satisfied)


def classified_yet_starved(
    raw_edges: list[dict[str, Any]],
    catalogs: dict[str, IoBoundaryCatalog],
    starved: "Optional[Iterable[str]]" = None,
) -> list[str]:
    """Modules reported starved although the classifier matched a call into them (WI-bobuf).

    THE CONTRADICTION ITSELF, as a value. :func:`method_starved_modules` says a
    module was called into but could never have been adjudicated;
    :func:`io_boundary.classify_call` matching an edge into that module says
    it was. Both cannot be true in one run. Row-level sweeps for this shape
    are limited by construction (see INV-nular, WI-komun, INV-fugus,
    INV-dihun, WI-zohuk / WI-dapap for instances); this asks the question of
    the OUTPUT, so a new shape is caught by a fixture before a user meets it.

    It does NOT satisfy the module: loosening starvation on "any classified
    edge" is refused (INV-fugus), because a blind analyzer's unstamped
    method-name edge can still match by name. It is the check, not the cure.
    :func:`_call_production_coverage` names the modules in its starvation
    reason as an internal inconsistency; ``starved`` is the starved list it
    already computed.
    """
    starved = set(
        method_starved_modules(raw_edges, catalogs) if starved is None else starved
    )
    if not starved:
        return []
    found: set[str] = set()
    for edge in raw_edges:
        if edge.get("type", "") not in _STARVATION_CALL_EDGE_TYPES:
            continue
        module = symbol_path_slot(edge.get("dst", ""))
        if module not in starved or module in found:
            continue
        if classify_call(catalogs, edge.get("dst", ""), edge.get("meta"),
                         dst_ref=_edge_dst_ref(edge)):
            found.add(module)
    return sorted(found)


def compute_boundary_coverage(
    raw_edges: list[dict[str, Any]],
    supported_languages: set[str],
    catalogs: dict[str, IoBoundaryCatalog],
    *,
    higher_fidelity_available: Optional[dict[str, str]] = None,
    first_party_packages: Optional[set[str]] = None,
    ecosystem_of: "Callable[[str], Optional[str]] | None" = None,
) -> BoundaryCoverage:
    """Decide whether the boundary analysis can support a clean verdict, and what
    such a verdict must disclose.

    ``ecosystem_of`` (:func:`ecosystem_stamp_lookup`) names which unclassified
    modules are dependencies; without it the untraced clause falls back to
    :func:`io_boundary.module_ecosystem`.

    TWO SIGNALS, ONE RESULT, AND THEY ARE NOT THE SAME KIND OF THING.
    :func:`_call_production_coverage` answers "could the analysis have seen this
    I/O at all" — a NO withholds the verdict. :func:`untyped_receiver_sites`
    answers "which calls did it see but not adjudicate" — a non-empty answer
    QUALIFIES a verdict it does not withhold, so it is stamped onto every result
    including a complete one (INV-fibis).

    Stamped HERE rather than at the call sites for the reason the ``catalogs``
    parameter is required rather than defaulted: a disclosure a caller can forget
    to attach fails open, and this one has one caller in the CLI plus many in
    tests.
    """
    coverage = _call_production_coverage(
        raw_edges, supported_languages, catalogs,
        frozenset(first_party_packages or ()), ecosystem_of,
    )
    coverage.untyped_receiver_sites = untyped_receiver_sites(raw_edges, catalogs)
    coverage.untyped_receiver_collisions = untyped_receiver_known_collisions(
        raw_edges, catalogs,
    )
    coverage.accessor_name_receiver_sites = accessor_name_receiver_sites(
        raw_edges, catalogs,
    )
    coverage.accessor_name_receiver_scope = accessor_name_receiver_scope(
        raw_edges, catalogs,
    )
    coverage.unknown_receiver_scope = unknown_receiver_scope(raw_edges, catalogs)
    coverage.community_typed_receiver_scope = community_typed_receiver_scope(
        raw_edges, catalogs,
    )
    coverage.deferred_crossing_sites = deferred_crossing_sites(
        raw_edges, catalogs,
    )
    # THE DECLARED SIGNALS, not read off the edge set: method-call blindness,
    # suppressed sink methods and construct-blind sinks (assigned at the end).
    # A language whose analyzer never emits an external instance-method call
    # edge produces the same empty set as a repository that simply makes no
    # such call, so the answer has to come from a dated declaration
    # (analyzer_disclosure). Scoped to languages whose catalogue actually
    # declares method-kind sinks, because a language that catalogues none
    # cannot be hurt by not seeing them.
    from .analyzer_disclosure import (
        construct_blind_catalogued_sinks,
        method_call_blind_languages,
        suppressed_catalogued_sinks,
    )
    # Scoped to languages PRESENT in this analysis, for the same reason its
    # sibling is: a disclosure about a language the repository does not contain
    # is noise, and a caveat that is always there is discounted by its reader.
    coverage.analysis_fidelity = analysis_fidelity(raw_edges, catalogs)
    # UNUSED, not merely available, and "unused" is decided from the pass IDs
    # that stamped ANY edge — not from the call-edge fidelity map. With
    # rust-analyzer ON, the SCIP pass can emit `references` and `contains` and
    # no external `calls`, so a check against the fidelity map would say "not
    # used" about a running backend, telling the reader to enable something
    # already enabled (see :func:`passes_that_ran`).
    _ran = passes_that_ran(raw_edges)
    coverage.higher_fidelity_available = {
        lang: backend
        for lang, backend in (higher_fidelity_available or {}).items()
        if lang in supported_languages
        and _BACKEND_PASS_IDS.get(backend, backend) not in _ran
    }
    coverage.load_bearing_grants = load_bearing_grants(
        raw_edges, catalogs, frozenset(first_party_packages or ()),
    )
    coverage.untraced_vouched_grants = untraced_vouched_grants(
        coverage.load_bearing_grants,
    )
    coverage.suppressed_sink_methods = {
        lang: sorted(hidden)
        for lang, catalog in catalogs.items()
        if lang in supported_languages
        and (hidden := suppressed_catalogued_sinks(lang, catalog))
    }
    coverage.construct_blind_sinks = {
        lang: sorted(hidden)
        for lang, catalog in catalogs.items()
        if lang in supported_languages
        and (hidden := construct_blind_catalogued_sinks(lang, catalog))
    }
    coverage.method_call_blind_languages = method_call_blind_languages(
        supported_languages,
        {
            lang for lang, catalog in catalogs.items()
            if any(reached_through_an_instance(getattr(p, "kind", ""))
                   for p in catalog.primitives)
        },
    )
    coverage.method_kind_counts = {
        lang: method_kind_count(catalogs[lang])
        for lang in coverage.method_call_blind_languages
    }
    return coverage


#: Pass id of ``linkers/build_target.py``. Held as a literal rather than imported
#: because importing a linker module REGISTERS it as a side effect, and a safety
#: gate must not change which linkers exist. ``test_config_language_call_edges``
#: asserts this equals that module's own ``PASS_ID``, so a rename cannot drift
#: the two apart silently (LIVE rule 11).
_BUILD_TARGET_PASS_ID = "build-target-linker"


def is_synthetic_build_target_call(edge: Mapping[str, Any]) -> bool:
    """True for the manifest -> entrypoint link a linker mints for traversal.

    WI-mital. ``linkers/build_target.py`` resolves each manifest
    ``defines_target`` edge to the ``main()`` it names and emits a **``calls``**
    edge, so a forward slice can traverse from a Cargo ``[[bin]]`` into the
    application. Its source is the build-target symbol, whose language slot is
    the MANIFEST's (``toml`` for Cargo.toml, ``manifest`` for the shared
    extractor). Counted, a data format would appear to "make calls", land in
    ``languages_with_calls - set(catalogs)``, and withhold every boundary and
    taint claim over a Rust binary crate on a file that performs no I/O.

    WHY THE ORIGIN AND NOT THE LANGUAGE. The obvious rule -- "a config-format
    language cannot call" -- is WRONG HERE: ``taxonomy``'s
    ``FileRole.ANALYZABLE`` describes a file's ROLE, not whether an analyzer
    exists, and several of the languages it marks non-analyzable DO have
    registered analyzers, ``dockerfile``, ``cmake``, ``hcl``, ``starlark``, ``just`` and
    ``jsonnet`` among them. A Dockerfile ``RUN curl ...`` is real I/O, so
    exempting the language would be a false all-clear -- the direction these
    gates exist to prevent. The synthetic edge is identified by what MINTED it,
    which no real analyzer output shares.

    It also covers the ``manifest`` pseudo-language for free: this linker walks
    every ``defines_target`` edge, whatever extractor produced it.

    BOTH ORIGIN SPELLINGS ARE HANDLED because ``Edge.origin`` is typed
    ``str | List[str]`` and only ``__post_init__`` normalises the bare string to
    a list -- so a properly constructed edge always serialises as a list,
    while the FIELD still permits the scalar. This reads a
    raw dict out of an artifact "that may predate either key or have been
    hand-edited", the same reason ``call_site_modes`` validates rather than
    trusts, so the scalar form is accepted rather than assumed away.
    """
    origin = edge.get("origin")
    if isinstance(origin, str):
        return origin == _BUILD_TARGET_PASS_ID
    if isinstance(origin, (list, tuple)):
        return _BUILD_TARGET_PASS_ID in origin
    return False


def _call_production_coverage(
    raw_edges: list[dict[str, Any]],
    supported_languages: set[str],
    catalogs: dict[str, IoBoundaryCatalog],
    first_party_packages: frozenset[str] = frozenset(),
    ecosystem_of: "Callable[[str], Optional[str]] | None" = None,
) -> BoundaryCoverage:
    """Decide whether the I/O boundary analysis can support a clean verdict.

    Coverage is derived from *call-edge production*, not from
    ``limits.skipped_languages`` (which lists only languages no analyzer
    pass ran for, so a pass that ran and emitted no call edges is absent from
    it) or from the bare
    fact that an analyzer pass ran (``analysis_runs`` records that a pass
    executed, not that it produced the call structure ``io_boundary`` needs).
    A supported language that was analyzed but emitted zero call edges (of
    :data:`_COVERAGE_CALL_EDGE_TYPES`) is *io-blind*: ``io_boundary`` tags I/O
    on call edges, so it saw none of that language's I/O (F69.A1).

    Args:
        raw_edges: Behavior-map edge dicts (``src`` / ``dst`` / ``type`` read).
        supported_languages: Languages present in the repo that have an I/O
            catalog (and could therefore have produced boundary chains).
        catalogs: Loaded I/O catalogs keyed by language. REQUIRED rather than
            defaulted: a safety gate that silently skips its own check when a
            caller forgets an argument fails open, which is the failure mode
            this function exists to prevent.

    Returns:
        ``BoundaryCoverage(complete=False, reason=...)`` when no call edges
        were produced at all, when a supported language produced none, or when
        the analysis called into modules the catalog cannot adjudicate;
        otherwise ``BoundaryCoverage(complete=True)``.
    """
    languages_with_calls: set[str] = set()
    total_call_edges = 0
    for edge in raw_edges:
        etype = edge.get("type", "")
        if etype not in _COVERAGE_CALL_EDGE_TYPES and not is_grpc_rpc_implementation(
            etype, edge.get("meta")
        ):
            continue
        src = edge.get("src", "")
        language = src.split(":", 1)[0] if ":" in src else ""
        if is_synthetic_build_target_call(edge):
            # A synthetic manifest -> entrypoint link, not a call site. It is
            # skipped ENTIRELY rather than merely kept out of
            # ``languages_with_calls``: counting it toward ``total_call_edges``
            # would let a repo whose only "calls" are build-target links claim
            # call production it does not have, and that error runs in the
            # permissive direction.
            continue
        total_call_edges += 1
        if language:
            languages_with_calls.add(language)

    if total_call_edges == 0:
        return BoundaryCoverage(
            complete=False,
            reason=(
                "the analysis produced no call edges at all (empty, "
                "wrong directory, or unanalyzable input), so no I/O could "
                "be detected"
            ),
        )

    # A language that CALLED into something and has no I/O catalogue at all
    # (INV-dabov). Derived here rather than taken as an argument, for the
    # reason the ``catalogs`` docstring gives: a safety gate a caller can
    # forget to arm fails open, and this one could not be armed by a caller —
    # the language never reaches ``supported_languages`` in the first place,
    # because ``cmd_verify_claims`` builds its catalogs dict under
    # ``if catalog.primitives:`` and drops an empty catalogue, and
    # ``_adjudicate_external_modules`` skips it on ``catalog is None``.
    # Without this gate the calls would be seen, none classified, and the
    # verdict ``confirmed`` (e.g. a Ruby fixture posting ``ENV['API_KEY']``
    # to a remote host, with no disclosure).
    #
    # CALL-SCOPED, NOT REPO-SCOPED, and the distinction is the whole design.
    # Keyed on languages PRESENT this would name markdown, gitignore, yaml,
    # toml and downgrade every verdict for a .gitignore. Keyed on languages
    # that emitted CALL EDGES it names the few real ones. The honest cost is
    # disclosed rather than hidden: a common language that makes calls and has
    # no catalogue downgrades many real repos to `inconclusive` — which is the
    # correct answer for a tool that cannot see what that code does.
    #
    # bash's catalogue covers only the shell's own redirections; cataloguing
    # external commands is ruled out by ADR-0016's implementation note —
    # cataloguing `curl` as `net_send` attributes curl's network activity to
    # the shell script, and no clean invariant separates `curl` from `git`.
    # Whatever a catalogue says, `_opaque_launch_sites` consults the producer
    # stamp first, so a launch stays opaque (INV-larol).
    uncatalogued = sorted(languages_with_calls - set(catalogs))
    if uncatalogued:
        return BoundaryCoverage(
            complete=False,
            reason=(
                # No trailing conclusion: verify_claim appends "; cannot
                # confirm the boundary is unused." to whatever this returns,
                # so repeating it here would print it twice. Every other
                # reason here states only the CAUSE for the same reason.
                f"language(s) {', '.join(uncatalogued)} made calls but have "
                f"no I/O catalog, so none of their I/O could be classified"
            ),
        )

    blind = sorted(supported_languages - languages_with_calls)
    if blind:
        return BoundaryCoverage(
            complete=False,
            reason=(
                f"supported language(s) {', '.join(blind)} were analyzed but "
                f"produced no call edges, so their I/O is invisible to the "
                f"boundary analysis"
            ),
        )

    starved = method_starved_modules(raw_edges, catalogs)
    if starved:
        # Ranked for the same reason as the uncatalogued list below: a
        # third-party module whose methods went unseen is the one a reader can
        # act on. The COUNT is unranked and unchanged.
        shown = _render_capped_names(
            _rank_modules_for_disclosure(starved, catalogs))
        # WI-bobuf: a starved module the classifier matched a call into in the
        # same run is a contradiction, not blindness. It still withholds (the
        # INV-fugus refusal), but the reason says which ones (WI-momiz).
        contradicted = classified_yet_starved(raw_edges, catalogs, starved)
        inconsistency = (
            f"; {len(contradicted)} of them ({_render_capped_names(contradicted)}) "
            f"also have a call the catalogue matched in this run, an internal "
            f"inconsistency rather than blindness"
            if contradicted else ""
        )
        return BoundaryCoverage(
            complete=False,
            reason=(
                f"the analysis calls into {len(starved)} module(s) whose "
                f"catalogued I/O is method-shaped ({shown}) but produced "
                f"no method call edge for any of them, so their I/O is "
                f"structurally invisible{inconsistency}"
            ),
        )

    # INV-gahuz: control leaves the process for a program whose I/O is not in
    # the edge set. Checked BEFORE the uncatalogued-module list below, and the
    # order is a deliberate courtesy rather than a tie-break: an uncatalogued
    # module is a gap the reader can CLOSE by cataloguing it, while an opaque
    # launch is categorical — no amount of cataloguing makes the launched
    # program visible. Reporting the fixable blocker first would send a reader
    # on an errand that cannot succeed, then move the goalpost on them.
    launches = _opaque_launch_sites(raw_edges, catalogs)
    # ONE WALK for both answers the gate needs from it (INV-dudal): the modules
    # no grant examined, and the shipped non-I/O sink sites that are examined
    # but opaque.
    adjudication = _adjudicate_external_modules(
        raw_edges, catalogs, first_party_packages, ecosystem_of,
    )
    unknown = sorted(adjudication.unknown)
    evaluations = adjudication.evaluations
    unclassified = _unclassified_modules_clause(
        adjudication.unknown, adjudication.unvouched_only, catalogs,
    )
    untraced_clause = _untraced_dependency_clause(
        adjudication.untraced, catalogs,
    ) + _unclassified_remedy(adjudication.unknown, adjudication.unvouched_only)
    # Launches first, then evaluations: one channel, because both are total
    # opacity and every consumer of ``opaque_sites`` already handles it.
    opaque = launches + sorted(evaluations)
    if opaque:
        # NOT ranked: these are SITES (commands, paths, ``eval``), not
        # modules, so `is_stdlib_module` has nothing to say about them and
        # asking would invent an order rather than reveal one.
        # DELIBERATELY NOT the "could not classify" wording used below: the
        # catalogue classified these exactly right, and blaming a missing row
        # would send the reader to add one that already exists. State the
        # opacity, which is the actual cause. No trailing conclusion —
        # ``verify_claim`` appends "; cannot confirm the boundary is unused."
        # WI-razuk: SAY WHAT ACTUALLY WITHHELD THE VERDICT. The launches above
        # are categorical but, on their own, they QUALIFY a clean verdict
        # rather than withhold one — that is the whole point of
        # ``qualifying_only``. So when ``unknown`` is also non-empty, stopping
        # at the launch text would hand the reader the blocker that did NOT
        # decide the verdict and silently drop the one that did — and the
        # unclassified list appears in no other channel.
        #
        # The launch stays FIRST, for the reason given above: the categorical
        # blocker before the fixable one. This is the second half of the
        # sentence, not a reordering — and it is appended ONLY when there is
        # something to name, so a repo whose launches ARE the sole blocker
        # reads with the launch clause alone.
        withheld_by = ""
        if unknown:
            withheld_by = (
                f"; and it makes calls into {unclassified}"
                f", which is what withholds the qualified verdict the "
                f"{'launches' if not evaluations else 'sites above'} "
                f"alone would have earned{untraced_clause}"
            )
        return BoundaryCoverage(
            complete=False,
            reason=(
                f"{_opaque_sites_reason(launches, sorted(evaluations))}, so "
                f"whether this I/O happens there was never examined{withheld_by}"
            ),
            opaque_sites=opaque,
            # ``not unknown`` is the whole qualification test: every check
            # above already passed to reach here, so an empty uncatalogued
            # list means these launches are the SOLE remaining blocker and a
            # verdict may be QUALIFIED rather than withheld (ADR-0016 §4).
            # Computed here, beside the evidence, so no caller can forget it.
            qualifying_only=not unknown,
        )

    if unknown:
        # THE WORDING IS LOAD-BEARING. The gate blames a module for the CALLS
        # it could not classify, and those modules often have extensive
        # coverage — ``os`` carries many rows — so "module(s) with no I/O
        # catalog coverage" would be false: for a fixture calling
        # ``json.dump(obj, fh)`` it would print "no I/O catalog coverage
        # (builtins, json)" directly above "2 fs_write chain(s) found", i.e.
        # found THROUGH those very modules. Naming the calls rather than the
        # modules is also what makes the reason actionable — it says what to
        # catalogue. And it says which errand: a module no row classifies
        # needs a row; one only community rows classify needs someone to
        # vouch for them (WI-tobit).
        return BoundaryCoverage(
            complete=False,
            reason=(
                f"the analysis makes calls into {unclassified}, so "
                f"whether those calls perform this I/O was never examined"
                f"{untraced_clause}"
            ),
        )

    return BoundaryCoverage(complete=True)


def _unclassified_modules_clause(
    unknown: "AbstractSet[str]", unvouched_only: "AbstractSet[str]",
    catalogs: dict[str, IoBoundaryCatalog],
) -> str:
    """``N module(s) that no catalogue row classifies (...)``, and/or the
    modules only community rows classify, for the coverage reason.

    Two questions, each output naming its own (WI-tobit). io-boundaries
    lists a call a community row classified as a detection; here it is still
    unexamined (ADR-0047: an unvouched row never makes a verdict cleaner), so
    the reason says why rather than calling the module unclassifiable.
    """
    no_row = set(unknown) - set(unvouched_only)
    parts = []
    if no_row:
        parts.append(
            f"{len(no_row)} module(s) that no catalogue row classifies "
            f"({_render_capped_names(_rank_modules_for_disclosure(no_row, catalogs))})"
        )
    if unvouched_only:
        names = _render_capped_names(
            _rank_modules_for_disclosure(unvouched_only, catalogs))
        parts.append(
            f"{len(unvouched_only)} module(s) classified only by community "
            f"rows hypergumbo does not vouch for ({names})"
        )
    return " and ".join(parts)


def _unclassified_remedy(
    unknown: "AbstractSet[str]", unvouched_only: "AbstractSet[str]",
) -> str:
    """What the reader can do about the modules the coverage reason names.

    A module no row classifies needs rows of the reader's own, and one only
    community rows classify needs the reader to vouch for those rows. The
    sentence names the errand for each group present, and the command that
    prints the catalogue guide where both are written up, so a withheld
    verdict ends with a next step rather than only a cause.
    """
    errands = []
    if set(unknown) - set(unvouched_only):
        errands.append(
            "declare what those calls do in an io_primitives.d/ file of your own"
        )
    if unvouched_only:
        errands.append(
            "vouch for a community file by copying it there and deleting its "
            "`provenance: community` line"
        )
    if not errands:
        return ""
    return (
        f". To have them examined, {' or '.join(errands)} "
        f"(`hypergumbo catalog-inventory --guide`)"
    )


def _untraced_dependency_clause(
    untraced: "AbstractSet[str]", catalogs: dict[str, IoBoundaryCatalog],
) -> str:
    """``; N of them are untraced dependency source (...)`` or ``""`` (WI-pogar).

    APPENDED, never substituted: the unclassified-modules sentence stays true
    and stays first, because it names the errand that works for every module
    (catalogue the call). This adds the CAUSE for the ones that are installed
    dependency source -- the analysis never read them, which ADR-0016 §7
    rules is "I/O unknown, never clean" -- so a reader knows ``--trace-deps``
    or an overlay is the remedy rather than a missing stdlib row. Empty when no
    member is known to be a dependency, so a repo with none gets no clause.
    """
    if not untraced:
        return ""
    names = _render_capped_names(_rank_modules_for_disclosure(untraced, catalogs))
    return (
        f"; {len(untraced)} of them are untraced dependency source ({names}): "
        f"the analysis did not read their code, so their I/O is unknown, not "
        f"absent"
    )


def _default_coverage(boundary_map: BoundaryMap) -> BoundaryCoverage:
    """Coverage inferred from the boundary map alone, for direct callers that
    do not supply richer per-language coverage.

    An empty boundary map (no I/O edges at all) is treated as incomplete — a
    must_not_exist claim cannot be confirmed against an analysis that found no
    I/O whatsoever (INV-bitig). A non-empty map is treated as complete; the CLI
    supplies the stricter per-language signal that also catches a partially
    blind analysis (WI-kajil).
    """
    # INV-bitig gate: "did the analysis SEE any I/O at all?" — count BOTH
    # confirmed I/O (total_io_edges, real categories) AND the external_potential
    # bucket. total_io_edges excludes external_potential (WI-huhit/WI-foduh),
    # but external_potential>0 still means the analysis ran and found
    # (unclassified external) calls, so it is NOT an unanalyzed input; this
    # gate asks for "any boundary signal".
    if (
        boundary_map.total_io_edges == 0
        and boundary_map.external_potential_edges == 0
    ):
        return BoundaryCoverage(
            complete=False,
            reason=(
                "the boundary analysis found no I/O edges at all, so a clean "
                "verdict cannot be distinguished from an unanalyzed input"
            ),
        )
    return BoundaryCoverage(complete=True)


def verify_claim(
    claim: Claim,
    boundary_map: BoundaryMap,
    coverage: Optional[BoundaryCoverage] = None,
) -> ClaimVerdict:
    """Verify a boundary claim and stamp the fidelity behind the answer.

    ONE HOME FOR THE STAMP, and the count is the argument: this module builds a
    ``ClaimVerdict`` at many separate return sites, and a field set at each
    of them is a field the next one added will not set; stamping in one wrapper
    means no branch can omit which analyzer produced its edges (WI-lagod). The
    wrapper is deliberately thin — all the reasoning stays in
    :func:`_verify_claim_uncredited`.
    """
    verdict = _verify_claim_uncredited(claim, boundary_map, coverage)
    if coverage is not None:
        verdict.analysis_fidelity = dict(coverage.analysis_fidelity)
    return verdict


def _verify_claim_uncredited(
    claim: Claim,
    boundary_map: BoundaryMap,
    coverage: Optional[BoundaryCoverage] = None,
) -> ClaimVerdict:
    """Verify a single boundary-constraint claim against a boundary map.

    Args:
        claim: The claim to verify.
        boundary_map: The I/O boundary map to check against.
        coverage: Whether the boundary analysis is trustworthy enough to
            *confirm* a clean (zero-chain / within-limit) verdict. When
            ``None``, coverage is inferred from the map alone
            (:func:`_default_coverage`); the CLI always supplies the stricter
            per-language signal. When coverage is incomplete, a would-be
            ``confirmed`` verdict is downgraded to ``inconclusive`` so the tool
            never asserts a boundary is unused on an analysis that couldn't see
            it (WI-kajil / INV-bitig P0). Coverage never affects ``violated``
            verdicts: found evidence is positive regardless of blind spots.

    Returns:
        ClaimVerdict with the result.
    """
    if coverage is None:
        coverage = _default_coverage(boundary_map)

    entry = boundary_map.entries.get(claim.constraint_boundary)
    chain_count = len(entry.chains) if entry else 0

    # INV-fibis. Read ONCE, here, and consumed only on the clean paths below. A
    # ``violated`` verdict must not acquire it: finding evidence is trustworthy
    # regardless of what else went unadjudicated, and the whole discipline of
    # this module is that coverage gates the ALL-CLEAR and nothing else.
    #
    # SCOPED BY THE CLAIM'S OWN BOUNDARY, which is what keeps an unrelated dict
    # ``.get`` out of a ``net_send`` verdict — the mis-fire that rules out an
    # unscoped DOWNGRADE.
    untyped = coverage.untyped_receiver_sites.get(claim.constraint_boundary) or []
    # Read HERE, beside its sibling, and consumed only on the clean paths: the
    # two are complements over one population and reading them in one place is
    # what stops a later edit disclosing one and staying silent on the other.
    accessor_named = (
        coverage.accessor_name_receiver_sites.get(claim.constraint_boundary) or []
    )
    # ADR-0049 clause 3, scoped by the claim's own boundary for the same
    # reason the line above is: a listen site must not reach an fs_write
    # claim. Read here so it rides the ONE clean-caveat builder below and
    # cannot be forgotten on one of the four clean paths.
    deferred = coverage.deferred_crossing_sites.get(
        claim.constraint_boundary,
    ) or []
    _scope_sites, _scope_total, _scope_names = coverage.unknown_receiver_scope

    def _clean_caveats(
        base: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Every disclosure a CLEAN verdict on this claim owes its reader.

        ONE BUILDER, FOUR CLEAN PATHS. ``must_not_exist`` reaches a clean
        verdict twice (opaque-qualified and fully clean) and ``max_chains``
        twice more. Separate caveat lists per path would be two homes for one
        fact: each new disclosure would have to be added in four places, and
        the one that RUNS is not always the one a later reader edits.
        """
        out = list(base or [])
        if deferred:
            # ADR-0049 clause 3. FIRST among the clean-path caveats because it
            # is the categorical one: an untyped receiver is a call we saw and
            # could not adjudicate, while a deferred crossing is data we cannot
            # see arrive at all, and no amount of cataloguing changes that.
            out = _merge_caveat(
                out,
                _deferred_crossing_caveat(claim.constraint_boundary, deferred),
            )
        if untyped:
            out = _merge_caveat(
                out,
                _untyped_receiver_caveat(
                    claim.constraint_boundary, untyped,
                    collisions=coverage.untyped_receiver_collisions,
                ),
            )
        if accessor_named:
            # IMMEDIATELY AFTER ITS COMPLEMENT. A site moves from that list to
            # this one when the analyzer learns to type it, and adjacency here
            # is what makes that a change of SENTENCE rather than a change of
            # silence.
            out = _merge_caveat(
                out,
                _accessor_name_receiver_caveat(
                    claim.constraint_boundary, accessor_named,
                    coverage.accessor_name_receiver_scope,
                ),
            )
        if _scope_sites:
            out = _merge_caveat(
                out,
                _unknown_receiver_scope_caveat(
                    _scope_sites, _scope_total, _scope_names,
                ),
            )
        if coverage.community_typed_receiver_scope[0]:
            # IMMEDIATELY AFTER THE CAVEAT IT STANDS IN FOR: a community row
            # moves a site from that count to this one.
            out = _merge_caveat(
                out,
                _community_typed_receiver_caveat(
                    *coverage.community_typed_receiver_scope,
                ),
            )
        if coverage.method_call_blind_languages:
            out = _merge_caveat(
                out,
                _analyzer_method_call_blind_caveat(
                    coverage.method_call_blind_languages,
                    coverage.method_kind_counts,
                ),
            )
        if coverage.suppressed_sink_methods:
            out = _merge_caveat(
                out,
                _analyzer_suppressed_methods_caveat(
                    coverage.suppressed_sink_methods,
                ),
            )
        if coverage.construct_blind_sinks:
            out = _merge_caveat(
                out,
                _analyzer_construct_blind_caveat(coverage.construct_blind_sinks),
            )
        if coverage.higher_fidelity_available:
            out = _merge_caveat(
                out,
                _higher_fidelity_caveat(coverage.higher_fidelity_available),
            )
        return out

    # Check must_not_exist constraint
    if claim.constraint_must_not_exist:
        if chain_count == 0:
            # ADR-0016 §4: opacity QUALIFIES a clean verdict, it does not
            # withhold one — but only when the launches are the sole blocker.
            # Anything else incomplete is genuine blindness and still yields
            # ``inconclusive``, because a reader cannot tell which gap the
            # silence came from.
            if not coverage.complete and coverage.qualifying_only:
                # BOTH KINDS RIDE ONE VERDICT. A repo can launch a program AND
                # call through an untyped receiver, and _merge_caveat exists
                # so a second writer cannot overwrite the first (INV-virat).
                caveats = _clean_caveats(
                    [_opaque_boundary_caveat(coverage.opaque_sites)],
                )
                return ClaimVerdict(
                    claim_id=claim.id,
                    claim_text=claim.text,
                    verdict="confirmed_with_caveats",
                    details=(
                        f"No {claim.constraint_boundary} chains found in code "
                        f"the analysis could see."
                    ),
                    caveats=caveats,
                )
            if not coverage.complete:
                return ClaimVerdict(
                    claim_id=claim.id,
                    claim_text=claim.text,
                    verdict="inconclusive",
                    details=(
                        f"No {claim.constraint_boundary} chains found, but "
                        f"{coverage.reason}; cannot confirm the boundary is "
                        f"unused."
                    ),
                )
            caveats = _clean_caveats()
            if caveats:
                return ClaimVerdict(
                    claim_id=claim.id,
                    claim_text=claim.text,
                    verdict="confirmed_with_caveats",
                    details=(
                        f"No {claim.constraint_boundary} chains found in code "
                        f"the analysis could adjudicate."
                    ),
                    caveats=caveats,
                )
            return ClaimVerdict(
                claim_id=claim.id,
                claim_text=claim.text,
                verdict="confirmed",
                details=f"No {claim.constraint_boundary} chains found.",
            )
        return ClaimVerdict(
            claim_id=claim.id,
            claim_text=claim.text,
            verdict="violated",
            evidence_count=chain_count,
            details=(
                f"{chain_count} {claim.constraint_boundary} chain(s) found, "
                f"but claim requires none."
            ),
        )

    # Check max_chains constraint
    if claim.constraint_max_chains is not None:
        if chain_count <= claim.constraint_max_chains:
            if not coverage.complete:
                return ClaimVerdict(
                    claim_id=claim.id,
                    claim_text=claim.text,
                    verdict="inconclusive",
                    details=(
                        f"{chain_count} {claim.constraint_boundary} chain(s) "
                        f"found, within limit of {claim.constraint_max_chains}, "
                        f"but {coverage.reason}; cannot confirm the limit holds."
                    ),
                )
            details = (
                f"{chain_count} {claim.constraint_boundary} chain(s) found, "
                f"within limit of {claim.constraint_max_chains}."
            )
            # THE SAME ASSERTION ABOUT ABSENCE, one chain-count over: "within
            # limit" says no FURTHER chains exist, which rests on exactly the
            # completeness ``must_not_exist`` rests on. ``BoundaryCoverage``'s
            # docstring already treats the two together, and gating one while
            # leaving the other silent is the two-homes-for-one-fact defect
            # (L8) written into a single function.
            caveats = _clean_caveats()
            if caveats:
                return ClaimVerdict(
                    claim_id=claim.id,
                    claim_text=claim.text,
                    verdict="confirmed_with_caveats",
                    details=details,
                    caveats=caveats,
                )
            return ClaimVerdict(
                claim_id=claim.id,
                claim_text=claim.text,
                verdict="confirmed",
                details=details,
            )
        return ClaimVerdict(
            claim_id=claim.id,
            claim_text=claim.text,
            verdict="violated",
            evidence_count=chain_count,
            details=(
                f"{chain_count} {claim.constraint_boundary} chain(s) found, "
                f"exceeds limit of {claim.constraint_max_chains}."
            ),
        )

    # No constraint matched — inconclusive, never "confirmed": a claim with
    # no machinery to verify it must not be silently confirmed (ADR-0033
    # Phase 3, WI-rolol; INV-bitig).
    return ClaimVerdict(
        claim_id=claim.id,
        claim_text=claim.text,
        verdict="inconclusive",
        details=(
            "No machine-checkable constraint on this claim. The claim "
            "may be true, but verify-claims has nothing to assert against."
        ),
    )


def _flow_identity(v: "TaintFlowFinding") -> tuple[Any, ...]:
    """Full per-flow identity of a taint finding (WI-kikis).

    Two findings are "the same flow" iff their source/sink symbols, primitive
    names, and call-graph path all match — so verbatim-duplicate findings
    collapse while flows that merely share a primitive NAME (distinct symbols)
    stay distinct.

    Keyed on the SET fields rather than the witness scalars (INV-karud): after
    the propagator's situation collapse a finding's claim is its primitive
    sets, and two situations can share a witness scalar while claiming
    different sets. The scalars would make those one row.
    """
    return (
        v.source_primitives,
        v.source_symbol,
        v.sink_primitives,
        v.sink_symbols,
        tuple(v.path),
        # Two reads, or two uses, in one function are two flows.
        v.value_route,
    )


#: How many primitive names one rendered row spells out before switching to a
#: count. A situation on a large symbol can name dozens of primitives, and a
#: prose row that long is not read.
#: The full sets are always in the structured ``evidence`` row.
_MAX_RENDERED_PRIMITIVES = 3

#: How many followed flows a verdict's sentence spells out; each is its own
#: read and use, so a cut-off one is a place the reader would not see.
_MAX_FOLLOWED_ROWS = 10


def _render_primitives(names: "tuple[str, ...]") -> str:
    """Comma-joined primitive names, capped with an explicit remainder."""
    if len(names) <= _MAX_RENDERED_PRIMITIVES:
        return ", ".join(names)
    shown = ", ".join(names[:_MAX_RENDERED_PRIMITIVES])
    return f"{shown} (+{len(names) - _MAX_RENDERED_PRIMITIVES} more)"


def source_names(
    primitives: Sequence[str], parameters: Collection[str],
) -> tuple[str, ...]:
    """The source primitives as a reader should see them.

    A request handler's request parameter is spelled
    ``<framework module>.<parameter>`` in the record (``http.server.self``),
    which reads as a call nobody made; it is shown as what it is: "the request
    (handler parameter `self`, http.server)". Every other name is unchanged.
    """
    return tuple(
        f"the request (handler parameter `{name.rsplit('.', 1)[1]}`, "
        f"{name.rsplit('.', 1)[0]})" if name in parameters else name
        for name in primitives
    )


def _render_flow(v: "TaintFlowFinding") -> str:
    """Render one violating flow with its drill-down identity (WI-kikis):
    ``<source_primitives> [<source_symbol>] -> <sink_primitives> [<sink>]``
    plus a hop count when the path routes through intermediate nodes.

    Renders the SETS, not the witness scalars (INV-karud). An unadjudicated
    finding stands for every pair between them, and printing one pair would
    name a data dependence the analysis never established while hiding the
    others. Names are module-qualified for the same reason the record carries
    them that way: ``Do`` is not checkable against a catalogue,
    ``net/http.Client.Do`` is.
    """
    row = (
        f"{_render_primitives(source_names(v.source_primitives, v.source_parameters))}"
        f" [{v.source_symbol}] -> "
        f"{_render_primitives(v.sink_primitives)}"
    )
    if len(v.sink_symbols) == 1:
        row += f" [{v.sink_symbols[0]}]"
    else:
        row += f" [{len(v.sink_symbols)} sink symbol(s)]"
    # path = [source, ...intermediate..., sink]; hops are the interior nodes.
    if len(v.path) > 2:
        row += f" via {len(v.path) - 2} hop(s)"
    # INV-komoj: the read is not in ``source_symbol``'s body; say where it is.
    if v.source_returned_by:
        row += (
            f", the value returned to it by {len(v.source_returned_by)} "
            "function(s)"
        )
    return row


def _followed_details(
    distinct: list["TaintFlowFinding"], wording: "ZoneWording",
) -> str:
    """The sentence of a violated claim whose flows were followed value by value.

    It claims what that walk established and no more: a read, a use, and no
    check FOUND in between. "Unsanitized" and "precise" are the call-graph
    arm's words and would say the rest was judged.
    """
    places = " ".join(
        f"({n}) {'; '.join(v.value_route)}."
        for n, v in enumerate(distinct[:_MAX_FOLLOWED_ROWS], 1))
    more = len(distinct) - _MAX_FOLLOWED_ROWS
    aside = f"; {wording.aside}" if wording.aside else ""
    return (
        f"{len(distinct)} place(s) where a {wording.value} is used as "
        f"{wording.noun} with no upper-bound check found between the read and "
        f"the use (followed through the code{aside}): {places}"
        + (f" And {more} more, in --json." if more > 0 else "")
    )


def _flow_evidence_dict(v: "TaintFlowFinding") -> dict[str, Any]:
    """Structured per-flow drill-down record for the verdict ``evidence`` list
    (WI-kikis) — the machine-readable counterpart of :func:`_render_flow`."""
    return {
        "source_symbol": v.source_symbol,
        "source_primitive": v.source_primitive,
        "source_module": v.source_module,
        "source_boundary": v.source_boundary,
        "sink_symbol": v.sink_symbol,
        "sink_primitive": v.sink_primitive,
        # WI-joruv: the MODULE the matched catalog entry declares, which is
        # frequently not recoverable from ``sink_symbol``. A Go sink emits
        # ``go:net/http:0-0:Do:external_symbol`` (package) while the catalog
        # entry is ``net/http.Client.Do`` (package.Type). Emitting only the
        # symbol leaves a *correct* match unverifiable — a reader cannot tell
        # it from a short-name collision without re-running the matcher,
        # which is precisely the "realizable by lookup" property INV-karud
        # asks for. Pure provenance: this changes no match.
        "sink_module": v.sink_module,
        "path": list(v.path),
        # HOW this flow was adjudicated (INV-karud c). Without these a reader
        # could not tell a flow the ADR-0017 §3a walk confirmed by data
        # dependence from one included by call reachability alone — and the
        # whole point of a `precise` label is that a consumer can act on it
        # differently. Like `source_module` (WI-joruv) and `source_boundary`
        # (WI-vazal), the pipeline computes it, so the record carries it.
        "confidence": v.confidence,
        "analysis_method": v.analysis_method,
        # INV-zidur: WHAT THE WALK RETURNED, beside which analysis ran.
        # ``analysis_method == "ddg_mixed"`` on an evidence row is two
        # different outcomes — the walk escaped, or it never ran because a
        # guard above it was not met (a flow the walk refuted is removed
        # before it reaches evidence) — and a consumer cannot tell
        # removal-on-knowledge from removal-on-ignorance without this. It is
        # the field ADR-0017 §7a's addressable domain has to be priced on, not
        # ``analysis_method`` (WI-kabif).
        "walk_verdict": v.walk_verdict,
        # INV-zidur: for ``not_attempted``, the FIRST guard that stopped the
        # walk. Reported because "the walk never ran" is not actionable on its
        # own and "which guard" is exactly what prices a remedy.
        "walk_blocked_by": v.walk_blocked_by,
        # The two scalars above are the REPRESENTATIVE's (INV-muhij). On a
        # collapsed row the other members may report something else -- a
        # group containing a ``sink_before_source`` member need not be
        # unanimous -- so a consumer deciding what this row is entitled to
        # claim must read the union rather than the scalar. Emitted HERE as
        # well as in ``TaintFlowFinding.to_dict`` because this record is a
        # second serializer, not a caller of it, so a field added to one must
        # be added to the other.
        "walk_verdict_values": list(v.walk_verdict_values),
        "walk_blocked_by_values": list(v.walk_blocked_by_values),
        # INV-karud: what this record actually claims. The scalars above are
        # the witness the `path` belongs to; these are the sets the finding
        # stands for, module-qualified so each is checkable by catalogue
        # lookup (clause a1). `collapsed_flow_count` keeps the pair count
        # reachable — the situation count replaces it in the prose, and a
        # consumer that wants the pair count must not have to re-derive it.
        "source_primitives": list(v.source_primitives),
        "sink_primitives": list(v.sink_primitives),
        "sink_symbols": list(v.sink_symbols),
        # INV-kakad: the sink CALL SITES, so the multiplier below is checkable
        # from the record. `sink_symbols` names callees, and one callee reached
        # from two callers is two pairs under one name, which without this
        # makes `collapsed_flow_count` look unreconcilable.
        "sink_call_sites": [list(site) for site in v.sink_call_sites],
        # INV-hopib: a stream-object sink names the calls it was written
        # through, so the record can be checked against its own line.
        "sink_carriers": list(v.sink_carriers),
        "collapsed_flow_count": v.collapsed_flow_count,
        # ADR-0061 ruling 2 (WI-dikit): community sanitizers this route crosses
        # that were NOT credited -- vouched for, they would have cleared it.
        "withheld_sanitizers": list(v.withheld_sanitizers),
        # INV-komoj: the functions whose RETURN carried the value to
        # ``source_symbol``. Non-empty means the read is not in
        # ``source_symbol``'s own body, so a reader checking the row against
        # the code must look in these.
        "source_returned_by": list(v.source_returned_by),
        "source_parameters": list(v.source_parameters),
        # The read, the calls it was passed at and the use, with their lines,
        # for a flow followed value by value; absent for every other flow.
        **({"value_route": list(v.value_route)} if v.value_route else {}),
    }


#: Disclosure-bucket keys for flows excluded from a claim verdict (WI-bifob).
#:
#: ``SOURCE_SCOPE_TEST`` is not the only test-side bucket. ``is_test_file``
#: is deliberately BROAD — it also matches ``bench/``, ``fixtures/``,
#: ``testdata/``, ``mocks/``, ``harnesses/`` and ``fv/`` — and reporting all of
#: that as ``test_sourced`` would tell the reader something false about, say, a
#: benchmark directory. So the breadth is KEPT and the rule that fired is
#: DISCLOSED: the bucket key carries the reason ``paths.classify_test_file``
#: returned. ``test_sourced`` means genuine test code only, and
#: ``declared_test_input_sourced`` means the analysed repository's own
#: ``.hypergumbo.toml`` (``test_input_dirs``) put the source out of scope
#: (ADR-0004 point 10). A new key in this open-keyed dict is not an envelope
#: change, for the caveat-kind paragraph's reason, so it does not bump
#: ``VERIFY_CLAIMS_SCHEMA_VERSION``.
SOURCE_SCOPE_PRODUCTION = "production"
SOURCE_SCOPE_TEST = "test_sourced"
SOURCE_SCOPE_MIGRATION = "migration_sourced"


def _symbol_path_slot(symbol_id: str) -> str:
    """Extract the path slot from ``{lang}:{path}:{span}:{name}:{kind}``.

    RIGHT-ANCHORED deliberately. Per ADR-0036 (D1a) the path slot is the one
    colon-TOLERANT slot in the grammar — ``dart:dart:io:0-0:module:module`` has
    path ``dart:io`` — while lang/span/name/kind are colon-free.

    Delegates to :func:`ir.symbol_path_slot`, the one home for this parse; a
    naive ``parts[1]`` copy truncates every colon-bearing module (a Rust
    ``std::io``) and makes matchers reject correctly-identified sinks.

    Returns the empty string for anything that is not a well-formed id, which
    the callers treat as "not test, not migration" — an unparseable source is
    not evidence for excluding a flow.
    """
    return symbol_path_slot(symbol_id)


def _credited_sanitizers(
    findings: list["TaintFlowFinding"],
) -> tuple[list[str], set[str]]:
    """Which sanitizers the barrier credited, and which of them a user supplied.

    ONE HOME FOR ONE FACT. Two surfaces are built from this — the attribution
    string a human reads (:func:`_sanitizer_attribution`) and the caveat a
    machine branches on (:data:`CAVEAT_USER_SUPPLIED_SANITIZER`) — and deriving
    it twice is how they come to disagree about whether the same run rested on
    a repo-supplied entry. ``test_prose_and_verdict_value_cannot_disagree``
    asserts the two move together in both directions.

    Returns ``(named, repo_supplied)``: every credited sanitizer in first-seen
    order, and the subset that came from a user catalogue path. Order is
    preserved rather than sorted because the rendered clause reads as a list of
    candidates and a stable order makes verdict text diffable across runs.

    WHAT ``repo_supplied`` NON-EMPTY DOES AND DOES NOT ESTABLISH. It says a
    user-supplied entry was among the sanitizers credited on some flow the
    verdict rests on. It does NOT prove that entry was strictly necessary: a
    flow can credit a shipped sanitizer AND a user-supplied one, in which case
    removing the user entry might leave the flow sanitized anyway. Reporting a
    caveat there is the conservative direction on a security surface, and it is
    named here rather than hidden behind the word "load-bearing" — the exact
    counterfactual would require re-running propagation without the user layer,
    which this does not do.
    """
    named: list[str] = []
    repo_supplied: set[str] = set()
    for finding in findings:
        if not getattr(finding, "sanitized", False):
            # UNREACHABLE FROM THE ONLY CALLER, and kept anyway. The clause
            # this feeds is built only on the ``confirmed`` path, where every
            # constrained flow is sanitized by construction (an unsanitized one
            # would have made the verdict ``violated``). It is kept rather than
            # deleted because the failure it prevents is a WRONG SAFETY
            # STATEMENT — attributing a protection to a flow that reached the
            # sink unprotected — and the caller's guarantee is incidental to
            # this function rather than expressed in its signature.
            continue  # pragma: no cover
        for name in getattr(finding, "sanitized_by", ()) or ():
            if name not in named:
                named.append(name)
        repo_supplied.update(getattr(finding, "sanitized_by_user_supplied", ()) or ())
    return named, repo_supplied


def _sanitizer_attribution(findings: list["TaintFlowFinding"]) -> str:
    """Name the sanitizers holding a clean verdict up, marking repo-supplied ones.

    INV-pojib. Built from the sanitized-flow COUNT alone, "a sanitizer
    protects every route" would read identically whether the sanitizer was
    ``javax.crypto.Cipher.doFinal`` from the shipped built-in catalogue or a
    no-op function the ANALYSED REPOSITORY declared about itself — e.g. a
    fixture doing ``os.remove(launder(os.environ["API_KEY"]))``, where
    ``launder`` returns its argument unchanged, turns ``violated`` into a
    clean verdict on the strength of an 8-line sanitizer file.

    WHY MARKING ONLY THE REPO-SUPPLIED ONES IS THE POINT. A caveat printed on
    every sanitized verdict would carry no information, and a reader learns to
    discount a caveat that is always there — which is the failure this is meant
    to correct rather than a milder form of it. So the built-in case is named
    and NOT marked, and the discriminator test pins that.

    THIS DOES NOT CHANGE A VERDICT. It changes what a verdict SAYS. The verdict
    value (``confirmed_with_caveats``, exit code 3) comes from the
    :data:`CAVEAT_USER_SUPPLIED_SANITIZER` caveat the caller raises separately.
    """
    named, repo_supplied = _credited_sanitizers(findings)
    if not named:
        # A sanitized flow whose sanitizer was not recorded. Say nothing rather
        # than guess: the propagators populate this, and a flow constructed by
        # a consumer that does not is better served by the unattributed clause
        # than by a claim about a sanitizer nobody named.
        return ""
    shown = ", ".join(
        f"{name} (user-supplied)" if name in repo_supplied else name
        for name in named
    )
    # "via X" WHEN ONE CANDIDATE, "one of" WHEN SEVERAL, because the barrier
    # records which sanitizers COULD have fired, not which did. Every
    # ``*.encrypt`` row in the cryptography sanitizer file matches a bare
    # ``encrypt`` callee, so a credited ``Fernet.encrypt`` call has several
    # candidates and naming one would be a fact the analysis never established
    # (it could print ``ChaCha20Poly1305.encrypt`` for a Fernet call).
    if len(named) == 1:
        return f" (via {shown})"
    return f" (barrier matched one of: {shown})"


def _source_scope(finding: "TaintFlowFinding") -> str:
    """Classify a flow by whether its SOURCE is production code.

    The SOURCE side is what is classified, not the sink. A test that reaches a
    real network primitive is still a test doing its job; a production function
    that reaches a primitive inside a test helper is still a production flow.
    The question the claim asks is "does the shipped application do this", and
    that is decided by where the data enters.
    """
    return symbol_source_scope(getattr(finding, "source_symbol", "") or "")


def symbol_source_scope(symbol_id: str) -> str:
    """Classify a SYMBOL ID by whether it is production code.

    Shared by :func:`_source_scope` and the taint LANGUAGE CENSUS in
    ``commands.taint_coverage`` (INV-dabuf). Without one shared classifier, a single fixture file in a
    language with no taint catalogue could block every claim in the repo
    while a taint FLOW out of that same file is excluded as non-production —
    one tool, two answers about whether a fixture counts (L53: a second home
    for one fact drifts immediately).
    """
    path = _symbol_path_slot(symbol_id)
    if not path:
        return SOURCE_SCOPE_PRODUCTION
    # ``classify_test_file`` IS ``is_test_file`` — the boolean is defined as
    # "reason is not None" — so asking for the reason changes which flows are
    # excluded not at all. It changes only what the disclosure is allowed to
    # call them. Re-deriving the categories here instead would put a second
    # copy of a production classification in a consumer (L53).
    reason = classify_test_file(path)
    if reason is not None:
        return f"{reason}_sourced"
    if is_migration_file(path):
        return SOURCE_SCOPE_MIGRATION
    return SOURCE_SCOPE_PRODUCTION


def _displaced_shipped_entries(
    tf: "TaintFlowConstraint",
    displaced_sinks: Mapping[str, Sequence[Any]] | None,
    displaced_sources: Mapping[str, Sequence[Any]] | None,
) -> list[str]:
    """Shipped entries a user row replaced that could have decided THIS claim.

    The zone/label equality test is what keeps this a qualified opinion rather
    than noise: a displaced sink whose shipped zone is some OTHER zone could
    not have produced evidence for this claim, and a user row that moves a sink
    INTO the prohibited zone adds findings rather than removing them.
    """
    hits: list[str] = []
    for lang, entries in (displaced_sinks or {}).items():
        for e in entries:
            if getattr(e, "zone", None) == tf.prohibited_sink_zone:
                hits.append(f"{lang}:{e.module}.{e.name} [sink/{e.zone}]")
    for lang, entries in (displaced_sources or {}).items():
        for e in entries:
            if getattr(e, "taint_label", None) == tf.source_taint:
                hits.append(
                    f"{lang}:{e.module}.{e.name} [source/{e.taint_label}]"
                )
    return sorted(set(hits))


#: What an unmatched row's ``standing`` says in the text note.
_STANDING_TEXT: Final[dict[str, str]] = {
    "qualifies": "not verified: qualifies claims on {declares}",
    "declared_never_called": "declared here, never called",
    "untyped_receiver_disclosed": (
        "called only on receivers of unknown type "
        "(see unknown_receiver_scope)"
    ),
    "user_directory": "from your taint_*.d/: listed only",
    "sanitizer": "a sanitizer: it removed no flow",
}


def unmatched_row_standing(row: Any, disclosed_methods: Sequence[str]) -> str:
    """Whether an unmatched row qualifies a verdict, and if not, why not.

    One of the keys of :data:`_STANDING_TEXT`. ``qualifies`` is the residue:
    the row was named for this run, and either calls of its name exist that it
    did not match (a wrong module), or neither a call nor a declaration of
    that name was found (a misspelling, or a function the repository does not
    use; the two cannot be told apart). See :data:`CAVEAT_UNMATCHED_USER_ROW`.

    ``disclosed_methods`` are the method names ``unknown_receiver_scope``
    lists for the run. A row whose same-name calls are all recorded under the
    ``external`` placeholder, and whose name is among them, failed to match
    for the receiver's type and nothing else, and that caveat already says so
    on every clean taint verdict of the run.
    """
    if row.role == "sanitizer":
        return "sanitizer"
    if not row.named_for_this_run:
        return "user_directory"
    recorded = set(row.same_name_calls_recorded_under)
    if recorded:
        leaf = row.qualified_name.replace("::", ".").rsplit(".", 1)[-1]
        if recorded == {"external"} and leaf in disclosed_methods:
            return "untyped_receiver_disclosed"
        return "qualifies"
    return "declared_never_called" if row.declared_in_repository else "qualifies"


def _unmatched_rows_bearing_on(
    tf: "TaintFlowConstraint",
    unmatched_user_rows: Sequence[Any],
    disclosed_methods: Sequence[str],
) -> "tuple[list[str], list[str]]":
    """The qualifying unmatched rows that could have decided THIS claim.

    A source row for the claim's label or a sink row for its zone, whose
    standing is ``qualifies``. Two lists: the rows whose same-name calls were
    recorded elsewhere, and the rows nothing in the repository names.
    """
    wanted = {("source", tf.source_taint), ("sink", tf.prohibited_sink_zone)}
    elsewhere: set[str] = set()
    nowhere: set[str] = set()
    for row in unmatched_user_rows:
        if (row.role, row.declares) not in wanted:
            continue
        if unmatched_row_standing(row, disclosed_methods) != "qualifies":
            continue
        (elsewhere if row.same_name_calls_recorded_under else nowhere).add(
            f"{row.language}:{row.qualified_name} [{row.role}/{row.declares}]")
    return sorted(elsewhere), sorted(nowhere)


def unmatched_user_rows_dict(
    rows: Sequence[Any],
    languages_not_analysed: Mapping[str, int],
    disclosed_methods: Sequence[str] = (),
) -> dict[str, Any]:
    """The JSON view of the user's rows that matched no call.

    Always both keys, so a consumer reads an empty list as "every row of
    yours matched" and never as "this run did not look". Each row carries its
    ``standing`` (:func:`unmatched_row_standing`).
    """
    return {
        "rows": [
            {**row.to_dict(),
             "standing": unmatched_row_standing(row, disclosed_methods)}
            for row in rows
        ],
        "languages_not_analysed": dict(languages_not_analysed),
    }


#: How many evidence rows the text view prints per verdict. JSON carries up
#: to ``_MAX_EVIDENCE_ROWS``; five routes fit a screen and name the pattern.
TEXT_EVIDENCE_ROWS = 5

#: The icon the text view prints per verdict. ``confirmed_with_caveats`` has
#: its own on purpose (INV-pojib): sharing ✓ with ``confirmed`` would present
#: a verdict a user-supplied entry is holding up as a clean one, and sharing ?
#: with ``inconclusive`` would say the analysis could not look, which is
#: false. Any other value is ``inconclusive``.
_VERDICT_ICONS = {
    "confirmed": "✓", "confirmed_with_caveats": "!", "violated": "✗",
}

#: The seam between what a taint verdict found and why it is withheld. The
#: reason after it is the same text on every claim one blind spot withholds.
_WITHHELD_SEAM = " NOT CONFIRMED: "


def _where(symbol_id: str) -> str:
    """A symbol id as a reader locates it: ``name (path:line)``.

    A symbol outside the analysed code has the span ``0-0`` and no line worth
    printing; it is shown as ``module.name`` (``subprocess.run``), or the bare
    name when the module slot is the ``external`` placeholder. An id that does
    not parse is returned whole.
    """
    path, name = symbol_path_slot(symbol_id), symbol_name_slot(symbol_id)
    if not name:
        return symbol_id
    language = symbol_id.split(":", 1)[0]
    start = symbol_id[len(language) + len(path) + 2:].split("-", 1)[0]
    if not start.isdigit() or start == "0":
        return f"{path}.{name}" if path and path != "external" else name
    return f"{name} ({path}:{start})"


def render_evidence_text(
    verdict: "ClaimVerdict", *, limit: int = TEXT_EVIDENCE_ROWS,
) -> list[str]:
    """The route of each flow behind a taint verdict, for the text view.

    The same facts ``--format json`` carries per evidence row: the two ends,
    the functions between them (``path``) and the functions the sink is called
    in (``sink_call_sites``). ``details`` names only the ends, and a reader
    deciding whether a finding is real needs the functions that carry the
    value. Rows past ``limit`` are counted in the heading, never dropped
    silently. Empty for a verdict with no evidence rows.
    """
    if not verdict.evidence:
        return []
    shown = verdict.evidence[:limit]
    lines = [
        f"    Evidence ({len(shown)} of {verdict.evidence_count} flow(s); "
        f"--format json has every field):"
    ]
    for row in shown:
        source = ", ".join(source_names(
            row.get("source_primitives") or (),
            row.get("source_parameters") or ())) or "?"
        sink = ", ".join(row.get("sink_primitives") or ()) or "?"
        how = ", ".join(
            str(row[key]) for key in ("analysis_method", "confidence")
            if row.get(key))
        lines.append(f"      {source} -> {sink}" + (f"  [{how}]" if how else ""))
        if row.get("path"):
            lines.append(
                "        path: " + " -> ".join(_where(s) for s in row["path"]))
        callers = list(dict.fromkeys(
            _where(site[0]) for site in row.get("sink_call_sites") or ()))
        if callers:
            lines.append(f"        sink called in: {', '.join(callers)}")
    return lines


def render_verdicts_text(
    verdicts: Sequence["ClaimVerdict"], *, brief: bool = False,
) -> list[str]:
    """Every verdict as the text view prints it.

    Per verdict: the claim, the verdict, its explanation, the routes behind it
    (:func:`render_evidence_text`) and its caveats. ``brief`` says a repeated
    explanation once: a withholding reason or a caveat already printed for an
    earlier claim is replaced by a pointer to that claim. One blind spot
    withholds every claim it touches with the same paragraph, and on a claims
    file of any size the repeats bury the verdicts.
    """
    lines: list[str] = []
    said: dict[str, str] = {}

    def once(text: str, claim_id: str) -> "str | None":
        """``None`` the first time ``text`` is printed, else who printed it."""
        if not brief:
            return None
        if text in said:
            return said[text]
        said[text] = claim_id
        return None

    for verdict in verdicts:
        icon = _VERDICT_ICONS.get(verdict.verdict, "?")
        lines.append(f"  {icon} [{verdict.claim_id}] {verdict.claim_text}")
        lines.append(f"    Verdict: {verdict.verdict}")
        if verdict.details:
            found, seam, reason = verdict.details.partition(_WITHHELD_SEAM)
            earlier = once(reason, verdict.claim_id) if seam else None
            lines.append(
                f"    {found}{seam}same reason as [{earlier}]." if earlier
                else f"    {verdict.details}")
        lines.extend(render_evidence_text(verdict))
        for caveat in verdict.caveats:
            earlier = once(caveat["detail"], verdict.claim_id)
            lines.append(
                f"    CAVEAT ({caveat['kind']}): "
                + (f"same as for [{earlier}]." if earlier else caveat["detail"]))
    return lines


#: What ``--brief`` prints in place of the notes it leaves out, so their
#: absence is never read as there being none.
BRIEF_OMISSION_LINE = (
    "(--brief left out the data-flow coverage and catalogue notes; run "
    "without it, or with --format json, to read them.)"
)


def render_unmatched_user_rows_text(
    rows: Sequence[Any],
    languages_not_analysed: Mapping[str, int],
    disclosed_methods: Sequence[str] = (),
) -> list[str]:
    """The same report for the text view; empty when there is nothing to say."""
    lines: list[str] = []
    if rows:
        lines += [
            "",
            f"NOTE: {len(rows)} catalogue row(s) of yours matched no call in "
            f"this repository, so they derived nothing:",
        ]
        for row in rows:
            standing = _STANDING_TEXT[
                unmatched_row_standing(row, disclosed_methods)
            ].format(declares=row.declares)
            lines.append(
                f"  {row.role.ljust(9)}  {row.language}  {row.qualified_name}"
                f"  ({row.declares})  -- {standing}")
            if row.same_name_calls_recorded_under:
                leaf = row.qualified_name.replace("::", ".").rsplit(".", 1)[-1]
                lines.append(
                    f"      calls named {leaf} are recorded under module: "
                    + ", ".join(row.same_name_calls_recorded_under))
        lines += [
            "  A claim about one of those labels or zones found no flow from "
            "that row because",
            "  the row named nothing here, which is not evidence the code is "
            "clean. `module:` must",
            "  be the module the analyzer recorded for the call, shown above "
            "where a call of the",
            "  same name exists (`external` means none was recorded: leave "
            "`module:` out).",
            "  A row marked `not verified` has a name nothing here confirms: "
            "a clean verdict over",
            "  its label or zone is confirmed_with_caveats (exit 3) and "
            "names the row.",
        ]
    if languages_not_analysed:
        shown = ", ".join(
            f"{language} ({count})"
            for language, count in languages_not_analysed.items())
        lines += [
            "",
            "NOTE: catalogue rows of yours are filed under language(s) taint "
            "analysis did not run",
            f"  for in this repository, so they were asked nothing: {shown}.",
        ]
    return lines


def verify_taint_claim(
    claim: Claim,
    findings: list[Any],
    include_non_production: bool = False,
    *,
    displaced_sinks: Mapping[str, Sequence[Any]] | None = None,
    displaced_sources: Mapping[str, Sequence[Any]] | None = None,
    coverage: Optional[BoundaryCoverage] = None,
    credited_user_summaries: "AbstractSet[str] | None" = None,
    withheld_community_summaries: "Sequence[str]" = (),
    withheld_community_trust: "Sequence[str]" = (),
    followed_wording: "Mapping[tuple[str, str], ZoneWording] | None" = None,
    unmatched_user_rows: Sequence[Any] = (),
) -> ClaimVerdict:
    """Verify a taint claim and stamp the fidelity behind the answer.

    The taint arm gets the same wrapper as the boundary arm so a run cannot
    credit its fidelity on one arm and stay silent on the other (INV-nuhun).
    """
    verdict = _verify_taint_claim_uncredited(
        claim, findings, include_non_production,
        displaced_sinks=displaced_sinks,
        displaced_sources=displaced_sources,
        coverage=coverage,
        credited_user_summaries=credited_user_summaries,
        withheld_community_summaries=withheld_community_summaries,
        withheld_community_trust=withheld_community_trust,
        followed_wording=followed_wording,
        unmatched_user_rows=unmatched_user_rows,
    )
    if coverage is not None:
        verdict.analysis_fidelity = dict(coverage.analysis_fidelity)
    return verdict


def _verify_taint_claim_uncredited(
    claim: Claim,
    findings: list[Any],
    include_non_production: bool = False,
    *,
    displaced_sinks: Mapping[str, Sequence[Any]] | None = None,
    displaced_sources: Mapping[str, Sequence[Any]] | None = None,
    coverage: Optional[BoundaryCoverage] = None,
    credited_user_summaries: "AbstractSet[str] | None" = None,
    withheld_community_summaries: "Sequence[str]" = (),
    withheld_community_trust: "Sequence[str]" = (),
    followed_wording: "Mapping[tuple[str, str], ZoneWording] | None" = None,
    unmatched_user_rows: Sequence[Any] = (),
) -> ClaimVerdict:
    """Verify a single taint-flow claim against propagation findings.

    Checks whether any TaintFlowFinding matches the claim's constraint:
    the source taint label flows to the prohibited sink zone without
    being sanitized.

    Args:
        claim: The claim with a taint_flow constraint.
        findings: List of TaintFlowFinding objects from propagation.
        include_non_production: Count flows whose SOURCE is test, fixture or
            migration code against the claim. Default False (WI-bifob): those
            flows are excluded from the verdict and disclosed in the verdict's
            ``excluded_flows`` bucket instead. Set True to treat every source
            as in scope.
        coverage: Boundary-analysis coverage, read ONLY on the clean path and
            ONLY for disclosures: the untyped-receiver sites (INV-nuhun), the
            deferred crossings whose shadowed boundary derives this claim's
            source label (INV-fogum), and the run-wide blindness signals.
            Taint claims are affected by coverage so that one invocation
            cannot disclose ``sendall`` on a ``net_send`` boundary claim and
            certify "no unsanitized host_secret data reaches network zone"
            two lines later, about the same call. Optional, and its absence
            adds no disclosure — a verdict must never invent one.

    Returns:
        ClaimVerdict with the result. ``excluded_flows`` reports what the
        production default set aside, on both the confirmed and violated paths.
    """
    tf = claim.constraint_taint_flow
    if tf is None:
        # No taint_flow constraint: inconclusive, never "confirmed", so a
        # claim with no taint_flow machinery to verify it is not silently
        # confirmed (ADR-0033 Phase 3, WI-rolol).
        return ClaimVerdict(
            claim_id=claim.id,
            claim_text=claim.text,
            verdict="inconclusive",
            details=(
                "No taint_flow constraint on this claim. "
                "verify_taint_claim cannot assert anything."
            ),
        )

    # A zone the C++ value walk decides is worded by what that walk asks.
    wording = (followed_wording or {}).get((tf.source_taint, tf.prohibited_sink_zone))

    # Filter findings matching this claim's taint label and sink zone.
    #
    # The propagators emit sanitized flows labelled rather than pruning them,
    # so ``not f.sanitized`` filters for real — and what it filters is counted
    # and disclosed rather than silently dropped, because "no path exists" and
    # "a path exists and your encrypt() call is what makes it safe" are
    # different facts, and only the second tells a reader what breaks if they
    # remove that call.
    constrained = [
        f for f in findings
        if f.taint_label == tf.source_taint
        and f.sink_zone == tf.prohibited_sink_zone
    ]
    matching = [f for f in constrained if not f.sanitized]
    sanitized_flows = len(constrained) - len(matching)

    # The SELECTS role (WI-bulag / arc T9): a flow whose sink can only have
    # been told WHICH resource to act on is EXCLUDED from the headline and
    # DISCLOSED with its own count, exactly as sanitized flows are above and
    # for the same reason -- "no path exists" and "a path exists and all it
    # does is name the file" are different facts. It stays a TRUE POSITIVE on
    # the correctness axis (WI-gohok); what it is not is USEFUL.
    #
    # The exclusion is STRUCTURAL, never a per-case judgement of how
    # interesting a finding is: it fires only where the CATALOGUE ROW declares
    # the sink takes no content argument, so the same sink always decides the
    # same way.
    resource_naming_flows = sum(1 for f in matching if f.resource_naming_only)
    matching = [f for f in matching if not f.resource_naming_only]

    # A sink the PROJECT declared ``trust_level: trusted`` (WI-lukoz). The same
    # exclude-and-disclose shape, on the project's word rather than the
    # catalogue's: the flow is real, and the count and the sentence say it was
    # set aside and why. Asked of the finding, never of the zone, so one
    # trusted sink does not clear its whole zone.
    trusted_sink_flows = sum(1 for f in matching if f.trusted_sink)
    matching = [f for f in matching if not f.trusted_sink]

    # A flow that starts at the program's own COMMAND LINE (WI-zidam). The same exclude-and-disclose shape, asked of the
    # SOURCE: argv is untrusted_input because the launcher chose it, and the
    # flows that adds are true and almost never useful. A claim that means a
    # launcher it does not trust (a setuid tool, a CLI behind a web form)
    # counts them with ``include_command_line: true``. Keyed on
    # ``source_boundary``, which is in the situation-collapse key, so a
    # collapsed row cannot be half-excluded (WI-gajir).
    command_line_flows = 0
    if not tf.include_command_line:
        command_line_flows = sum(
            1 for f in matching
            if f.source_boundary == COMMAND_LINE_SOURCE_BOUNDARY
        )
        matching = [
            f for f in matching
            if f.source_boundary != COMMAND_LINE_SOURCE_BOUNDARY
        ]

    # Production is the default scope, and what the default leaves out is
    # DISCLOSED rather than dropped (WI-bifob). A test that opens a listener is
    # not a network-exposure finding about the product, and a migration that
    # writes to the database is not an untrusted-input finding — yet because a
    # claim verdict is a DISJUNCTION over its flows, a single such flow would
    # be enough to hold a whole claim at `violated` forever, and no amount of
    # precision work elsewhere could move it (e.g. a conftest.py reading an
    # env var, a _test.go dialling TLS).
    excluded_flows: dict[str, int] = {}
    if include_non_production:
        violations = matching
    else:
        violations = []
        for finding in matching:
            scope = _source_scope(finding)
            if scope == SOURCE_SCOPE_PRODUCTION:
                violations.append(finding)
            else:
                excluded_flows[scope] = excluded_flows.get(scope, 0) + 1

    # INV-muhij remedy (3). A finding whose walk was blocked because EVERY sink call
    # precedes the source has no demonstrated route: `walk_blocked_by` means the walk
    # could not run, not that a flow exists. Such a row may not hold a claim at
    # `violated` ON ITS OWN — but it is still reported, because a loop can make a
    # textually-earlier sink genuinely reachable and this rule cannot check enclosure
    # per row.
    #
    # READ FROM `walk_blocked_by_values`, NEVER THE SCALAR. On a collapsed row the
    # scalar is `grp[0]`'s and says nothing about the other members, and a
    # group containing such a member need not be unanimous. The field's own
    # docstring states this constraint: "A rule may act on `walk_blocked_by_values ==
    # ("sink_before_source",)`; it may not act on the scalar."
    from .taint import WALK_BLOCKED_SINK_BEFORE_SOURCE

    deferred_flows = 0
    _verdict_carrying = []
    for finding in violations:
        if tuple(getattr(finding, "walk_blocked_by_values", ()) or ()) == (
            WALK_BLOCKED_SINK_BEFORE_SOURCE,
        ):
            deferred_flows += 1
        else:
            _verdict_carrying.append(finding)
    _deferred_only = bool(violations) and not _verdict_carrying
    if _deferred_only:
        # Every surviving flow is one the walk could not run. Report them, do not
        # let them carry the verdict. Falling into the no-violation branch below is
        # what makes that true of the VERDICT VALUE and therefore of the exit code.
        _deferred_evidence = [
            _flow_evidence_dict(v) for v in violations[:_MAX_EVIDENCE_ROWS]
        ]
        violations = []
    else:
        _deferred_evidence = []

    if not violations:
        excluded_clause = ""
        if excluded_flows:
            # State the exclusions on the CONFIRMED path especially. This is
            # where a silent filter would be most misleading: the claim reads
            # as clean, and the reader has no way to learn that flows existed
            # and were set aside by a policy they did not choose.
            parts = ", ".join(
                f"{count} {reason}"
                for reason, count in sorted(excluded_flows.items())
            )
            excluded_clause = (
                f" Excluded from this verdict as non-production: {parts} "
                f"(pass --include-non-production-sources to count them)."
            )
        # The confirmed path is where a sanitized flow matters MOST: the claim
        # reads clean, and the reason it reads clean may be a sanitizer the
        # reader is one refactor away from removing. Saying so turns "no
        # violation" into "no violation, and here is what is holding it".
        sanitized_clause = ""
        if sanitized_flows:
            sanitized_clause = (
                f" {sanitized_flows} flow(s) reach that zone but pass through "
                f"a sanitizer on every route"
                f"{_sanitizer_attribution(constrained)}."
            )
        trusted_sink_clause = ""
        if trusted_sink_flows:
            trusted_sink_clause = (
                f" {trusted_sink_flows} flow(s) reach that zone through a sink "
                f"the project's catalogue declares trusted (trust_level: "
                f"trusted); they are excluded on that declaration, not absent."
            )
        command_line_clause = ""
        if command_line_flows:
            command_line_clause = (
                f" {command_line_flows} flow(s) reach that zone from the "
                f"program's own command line; they are true flows set aside "
                f"as the launcher's choice, not an absence of flows "
                f"(include_command_line: true counts them)."
            )
        # Said in the SENTENCE, not only in the JSON key (WI-bulag / arc T9).
        # This is the confirmed path, where a silent exclusion is most
        # misleading: the claim reads clean and the reader has no way to learn
        # that flows reached the sink and were set aside. The wording says what
        # was excluded AND why it is not a clean bill of health -- naming a
        # resource is still a real flow, it is simply not the useful finding.
        resource_naming_clause = ""
        if resource_naming_flows:
            resource_naming_clause = (
                f" {resource_naming_flows} flow(s) reach that zone but can "
                f"only NAME the resource the sink acts on (no content argument "
                f"on that sink); they are true flows excluded as not useful, "
                f"not an absence of flows."
            )
        # INV-pojib (b)/(c). The sentence above names the repo-supplied
        # sanitizer; this puts it into the VERDICT VALUE, which is what the
        # exit code and every programmatic consumer read. Otherwise the
        # fixture whose whole content is
        # `os.remove(launder(os.environ["API_KEY"]))` would read `confirmed`
        # rc 0 on the strength of an 8-line file the repository supplied about
        # itself, byte-identical to rc 0 on a verdict the analysis earned
        # unaided.
        #
        # RAISED ONLY WHERE IT DISCRIMINATES. A caveat on every sanitized
        # verdict would carry no information and a reader would learn to
        # discount it, and as a verdict VALUE that mistake would have a wider
        # blast radius. The shipped-catalogue case stays plain `confirmed`,
        # pinned by
        # `test_a_built_in_sanitizer_still_earns_a_plain_confirmed`.
        _, repo_supplied = _credited_sanitizers(constrained)
        caveats: list[dict[str, Any]] = []
        # INV-faput. Sits beside the sanitizer caveat because it is the same
        # question one layer earlier: did the repository's own catalogue, not
        # the analysis, produce this clean verdict? The sanitizer case can be
        # attributed on the flow; this one cannot, because the displaced sink
        # left the catalogue before any flow was built.
        displaced = _displaced_shipped_entries(
            tf, displaced_sinks, displaced_sources,
        )
        if displaced:
            shown = ", ".join(displaced)
            caveats = _merge_caveat(caveats, {
                "kind": CAVEAT_DISPLACED_SHIPPED_ENTRY,
                "entries": displaced,
                "detail": (
                    f"This verdict is clean, but the analysed repository "
                    f"replaced {len(displaced)} catalogue entr(y/ies) that "
                    f"hypergumbo ships and that bear directly on this claim: "
                    f"{shown}. A replacement does not add to the catalogue — "
                    f"it removes the shipped entry, so any flow it would have "
                    f"caught was never constructed and cannot appear as a "
                    f"sanitized or excluded flow. The tool cannot check that "
                    f"the repository's replacement is equivalent."
                ),
            })
        elsewhere, nowhere = _unmatched_rows_bearing_on(
            tf, unmatched_user_rows,
            coverage.unknown_receiver_scope[2] if coverage is not None else (),
        )
        if elsewhere or nowhere:
            unmatched_detail = [
                f"This verdict is clean, but {len(elsewhere) + len(nowhere)} "
                f"catalogue row(s) named for this run that bear on this "
                f"claim matched no call in the repository, so no flow from "
                f"them was ever built."
            ]
            if elsewhere:
                unmatched_detail.append(
                    f"Calls of the same name exist and the row did not match "
                    f"them (its `module:` differs from the one recorded): "
                    f"{', '.join(elsewhere)}."
                )
            if nowhere:
                unmatched_detail.append(
                    f"No call and no declaration of that name was found: "
                    f"{', '.join(nowhere)}. The tool cannot tell a misspelled "
                    f"module or name from a function this repository does "
                    f"not use."
                )
            caveats = _merge_caveat(caveats, {
                "kind": CAVEAT_UNMATCHED_USER_ROW,
                "entries": sorted([*elsewhere, *nowhere]),
                "detail": " ".join(unmatched_detail),
            })
        if credited_user_summaries:
            # ADR-0047 ruling 10 (WI-sofov). A user-supplied TERMINATING
            # function summary is a sanitizer declaration by another name: it
            # closes a branch the walk would otherwise have followed, so a flow
            # that would have been reported was never constructed. That is the
            # structurally identical case CAVEAT_USER_SUPPLIED_SANITIZER
            # exists for, and granting the channel without it would
            # re-open INV-buzab's shape on a fresh surface -- the tool
            # answering "clean" on the strength of the user's own word, with
            # nothing saying so.
            #
            # SCOPE, STATED HONESTLY: this is RUN-scoped, not flow-scoped. A
            # terminated branch produces NO finding, so unlike a sanitized flow
            # there is nothing to attribute to THIS claim in particular. The
            # caveat therefore rides every confirming TAINT verdict in a run
            # where any user summary was credited, which over-discloses. That
            # is the safe direction -- the failure it prevents is a clean
            # verdict resting silently on a user's word -- but it is coarser
            # than the sanitizer caveat beside it and should not be mistaken
            # for per-flow precision.
            shown = ", ".join(sorted(credited_user_summaries))
            caveats.append({
                "kind": CAVEAT_USER_SUPPLIED_SANITIZER,
                "entries": sorted(credited_user_summaries),
                "detail": (
                    f"A function summary supplied from your own "
                    f"function_summaries.d/ was credited with CONSUMING a "
                    f"tainted value during this run, closing a branch the walk "
                    f"would otherwise have followed: {shown}. A terminating "
                    f"summary removes flows rather than adding them, so this "
                    f"clean verdict rests in part on your declaration; the "
                    f"tool cannot check that the named function really "
                    f"consumes what it is said to consume. Run-scoped: a "
                    f"terminated branch leaves no finding to attribute to one "
                    f"claim."
                ),
            })
        if repo_supplied:
            shown = ", ".join(sorted(repo_supplied))
            caveats.append({
                "kind": CAVEAT_USER_SUPPLIED_SANITIZER,
                "entries": sorted(repo_supplied),
                "detail": (
                    f"A sanitizer that did not ship with hypergumbo -- from "
                    f"a --taint-sanitizers flag, the claims file's "
                    f"extra_catalogs:, or your taint_sanitizers.d/ -- is "
                    f"credited with removing {sanitized_flows} flow(s) that "
                    f"would otherwise have been reported: {shown}. The tool "
                    f"cannot check that the named function neutralises the "
                    f"taint; it takes that file's word for it."
                ),
            })
        # INV-nuhun. Coverage caveats, raised only on this path. A
        # ``violated`` verdict never reaches here, which is the whole
        # discipline of this module: finding evidence is trustworthy
        # regardless of what went unadjudicated, and coverage gates the
        # ALL-CLEAR and nothing else.
        #
        # SCOPED BY THE CLAIM'S OWN SINK ZONE, the taint vocabulary's equivalent
        # of the boundary scoping in the other arm: an
        # unrelated dict ``.get``, catalogued as a ``database`` sink, cannot
        # touch a ``network`` verdict.
        if coverage is not None:
            # INV-fogum. ADR-0049 clause 3 for this arm: a deferred crossing
            # that shadows boundary B qualifies every clean verdict B would have
            # fed, and B feeds this claim when it DERIVES the claim's source
            # label. FIRST among the coverage caveats, as in the boundary arm,
            # because it is the categorical one. Scoped by the label, the taint
            # arm's own key, so a listener never reaches a host_secret claim.
            from .taint import AUTO_SOURCE_LABEL_MAP

            for shadowed, sites in sorted(
                coverage.deferred_crossing_sites.items(),
            ):
                if AUTO_SOURCE_LABEL_MAP.get(shadowed) == tf.source_taint:
                    caveats = _merge_caveat(caveats, _deferred_crossing_caveat(
                        shadowed, sites, arm=_ARM_TAINT,
                    ))
            zone_sites = coverage.untyped_receiver_zones.get(
                tf.prohibited_sink_zone,
            ) or []
            if zone_sites:
                caveats = _merge_caveat(caveats, _untyped_receiver_caveat(
                    tf.prohibited_sink_zone, zone_sites, arm=_ARM_TAINT,
                    collisions=coverage.untyped_receiver_collisions,
                ))
            # The UNSCOPED half, as in the boundary arm and reusing its
            # already-computed numbers rather than recounting. Reuse is the
            # point: one invocation must not print two different "N of M
            # method call sites" figures for one repository.
            _scope_sites, _scope_total, _scope_names = (
                coverage.unknown_receiver_scope
            )
            if _scope_sites:
                caveats = _merge_caveat(
                    caveats,
                    _unknown_receiver_scope_caveat(
                        _scope_sites, _scope_total, _scope_names,
                    ),
                )
            if coverage.community_typed_receiver_scope[0]:
                caveats = _merge_caveat(
                    caveats,
                    _community_typed_receiver_caveat(
                        *coverage.community_typed_receiver_scope,
                    ),
                )
            # The declared-blindness disclosure rides BOTH arms, so a run
            # cannot disclose on the boundary arm and stay silent on the taint
            # arm about the same unseen call (INV-nuhun).
            if coverage.method_call_blind_languages:
                caveats = _merge_caveat(
                    caveats,
                    _analyzer_method_call_blind_caveat(
                        coverage.method_call_blind_languages,
                        coverage.method_kind_counts,
                    ),
                )
            if coverage.suppressed_sink_methods:
                caveats = _merge_caveat(
                    caveats,
                    _analyzer_suppressed_methods_caveat(
                        coverage.suppressed_sink_methods,
                    ),
                )
            if coverage.construct_blind_sinks:
                caveats = _merge_caveat(
                    caveats,
                    _analyzer_construct_blind_caveat(
                        coverage.construct_blind_sinks,
                    ),
                )
            if coverage.higher_fidelity_available:
                caveats = _merge_caveat(
                    caveats,
                    _higher_fidelity_caveat(
                        coverage.higher_fidelity_available,
                    ),
                )
        # INV-muhij remedy (3). The rows are REPORTED, not dropped: they ride as
        # evidence and raise a caveat, so the verdict can never read as a plain
        # `confirmed` on their account and a reader is told what was set aside and
        # why. Verdict-neutrality is the whole remedy — the evidence does not
        # license removal.
        deferred_clause = ""
        if _deferred_only:
            deferred_clause = (
                f" {deferred_flows} flow(s) reach that zone but every sink call in "
                f"them PRECEDES its source, so the walk had no route to demonstrate; "
                f"they are reported below and do not carry this verdict."
            )
            caveats = _merge_caveat(caveats, {
                "kind": CAVEAT_SINK_BEFORE_SOURCE_ONLY,
                "flow_count": deferred_flows,
                "detail": (
                    f"Every flow found for this claim ({deferred_flows}) was blocked "
                    f"at `sink_before_source`: each sink call site precedes its "
                    f"source in the same function, so the walk could not run and the "
                    f"row is not evidence of a route. A loop CAN make a "
                    f"textually-earlier sink genuinely reachable, and this rule "
                    f"cannot check enclosure per row, so the rows are reported rather "
                    f"than removed. On the 16-repository census behind this rule, 1 "
                    f"of 14 such rows was true and none had a loop enclosing both "
                    f"calls."
                ),
            })
        clean = (
            f"No unsanitized {tf.source_taint} data reaches "
            f"{tf.prohibited_sink_zone} zone."
        )
        if wording is not None:
            clean = (
                f"No {wording.value} was found used as {wording.noun} without "
                f"an upper-bound check."
            )
        return ClaimVerdict(
            claim_id=claim.id,
            claim_text=claim.text,
            verdict=(
                "confirmed_with_caveats" if caveats else "confirmed"
            ),
            evidence=_deferred_evidence,
            evidence_count=deferred_flows,
            details=(
                f"{clean}"
                f"{sanitized_clause}{resource_naming_clause}{trusted_sink_clause}"
                f"{command_line_clause}{excluded_clause}{deferred_clause}"
            ),
            excluded_flows=excluded_flows,
            sanitized_flows=sanitized_flows,
            resource_naming_flows=resource_naming_flows,
            trusted_sink_flows=trusted_sink_flows,
            command_line_flows=command_line_flows,
            caveats=caveats,
        )

    # Build detailed violation message with per-flow drill-down evidence
    # (WI-kikis). A bare "<source_primitive> -> <sink_primitive>" pair is not
    # enough: many distinct source/sink SYMBOLS share a primitive NAME, so on
    # high-count claims the first few rows would be VERBATIM DUPLICATES with
    # no way to locate any individual flow. So: (a) deduplicate on the full
    # per-flow identity (source/sink symbol + primitive + call-graph path) so
    # genuinely-identical findings collapse and the shown rows are DISTINCT;
    # (b) render each shown row WITH its symbol IDs (and path-hop count) so
    # distinct flows are visibly distinct and drillable; (c) attach the
    # bounded structured ``evidence`` list to the verdict so a consumer can
    # triage programmatically even at high evidence counts.
    distinct_violations: list["TaintFlowFinding"] = []
    _seen_flows: set[tuple[Any, ...]] = set()
    for v in violations:
        identity = _flow_identity(v)
        if identity in _seen_flows:
            continue
        _seen_flows.add(identity)
        distinct_violations.append(v)

    # The headline number is the situation count, not the pair count
    # (INV-karud), so the pair count is disclosed rather than dropped. A reader who
    # wants "how many source->sink pairs" would otherwise have to sum
    # `collapsed_flow_count` across the evidence rows — and the evidence list
    # is capped, so that sum would be wrong above _MAX_EVIDENCE_ROWS.
    pair_total = sum(v.collapsed_flow_count for v in violations)
    pair_clause = ""
    if pair_total > len(violations):
        pair_clause = f" spanning {pair_total} source->sink pair(s)"

    paths_desc = "; ".join(_render_flow(v) for v in distinct_violations[:5])
    suffix = ""
    if len(distinct_violations) > 5:
        suffix = (
            f" (and {len(distinct_violations) - 5} more distinct flow(s))"
        )
    # Only disclose the distinct count when it differs from the raw total, so
    # the common no-duplicates case stays terse.
    distinct_clause = ""
    if len(distinct_violations) < len(violations):
        distinct_clause = f" ({len(distinct_violations)} distinct)"

    # WI-vazal: report WHICH boundary each counted flow entered through.
    # The label cannot carry it — three boundaries share `untrusted_input`.
    flow_origins: dict[str, int] = {}
    for finding in violations:
        origin = getattr(finding, "source_boundary", "") or "declared"
        flow_origins[origin] = flow_origins.get(origin, 0) + 1

    # INV-karud (c): report HOW each counted flow was adjudicated.
    #
    # Both breakdowns count `violations` — every flow the verdict rests on —
    # NOT `distinct_violations[:_MAX_EVIDENCE_ROWS]`. The shown rows are
    # deduplicated and capped, so a breakdown over them would silently
    # disagree with the `len(violations)` count printed beside it in `details`.
    analysis_methods: dict[str, int] = {}
    confidences: dict[str, int] = {}
    for finding in violations:
        method = getattr(finding, "analysis_method", "") or "structural"
        analysis_methods[method] = analysis_methods.get(method, 0) + 1
        conf = getattr(finding, "confidence", "") or "approximate"
        confidences[conf] = confidences.get(conf, 0) + 1

    # AGGREGATION POLICY, stated rather than left to `max()`. A verdict is a
    # DISJUNCTION over its flows, and after ADR-0017 §3a those flows can be
    # adjudicated differently — some by a data-dependence walk, some by call
    # reachability alone. Collapsing upward would claim a precision most flows
    # did not have; collapsing downward would erase the ones that earned it.
    # So the composition is reported. The single-value case stays terse (the
    # same shape as `distinct_clause` above): a verdict whose flows all agree
    # names the one label.
    if len(confidences) == 1:
        confidence_clause = next(iter(confidences))
    else:
        confidence_clause = ", ".join(
            f"{count} {name}" for name, count in sorted(confidences.items())
        )

    # Exclusions are disclosed "on the CONFIRMED path as well as the violated
    # one" (WI-bifob), and `commands/verify_claims.py` prints `details` alone —
    # so without this a TEXT-mode reader of a violated claim would never learn that flows were
    # set aside by a policy they did not choose. `flow_origins` (WI-vazal) is
    # decision-changing too: on an ORM-backed application every flow of a
    # violated claim can be database-read-to-database-write.
    #
    # Both are spliced into `details` rather than rendered by the CLI, because
    # `details` is where this module already puts the confirmed-path exclusion
    # clause — one home for the prose, not two.
    origins_clause = ", ".join(
        f"{count} {name}" for name, count in sorted(flow_origins.items())
    )
    excluded_clause = ""
    if excluded_flows:
        parts = ", ".join(
            f"{count} {reason}"
            for reason, count in sorted(excluded_flows.items())
        )
        excluded_clause = (
            f" Excluded from this verdict as non-production: {parts} "
            f"(pass --include-non-production-sources to count them)."
        )

    # WI-jivih / arc T8. A DECLARED BLINDNESS, surfaced on the path where
    # it costs the reader something. Most caveats in this module qualify a
    # CLEAN verdict; this one (like the withheld-community kinds) qualifies a
    # REPORTED finding, because a finding
    # rooted at a choice-shaped source can only ever be a SELECTION finding and
    # a claim whose question is injection reads a stronger fact than the label
    # states. Disclosure only -- the verdict VALUE and evidence_count are
    # untouched, so nothing moves between confirmed and violated.
    # A collapsed row stands for its whole group, so the test runs over
    # ``source_primitives``, not the witness scalar (WI-kufos).
    _choice_rows = [
        v for v in violations
        if v.taint_label == CHOICE_SHAPED_SOURCE_LABEL
        and any(is_choice_shaped_source(p) for p in v.source_primitives)
    ]
    _choice_sources = sorted({
        p.rsplit(".", 1)[-1]
        for v in _choice_rows for p in v.source_primitives
        if is_choice_shaped_source(p)
    })
    violated_caveats: list[dict[str, Any]] = []
    _withheld = sorted({
        name for v in violations for name in v.withheld_sanitizers
    })
    if _withheld:
        _withheld_flows = sum(1 for v in violations if v.withheld_sanitizers)
        violated_caveats.append({
            "kind": CAVEAT_WITHHELD_COMMUNITY_SANITIZER,
            "entries": _withheld,
            "detail": (
                f"{_withheld_flows} of these flow(s) pass through a sanitizer "
                f"from a COMMUNITY catalogue file, which hypergumbo ships "
                f"without maintaining and does not credit: "
                f"{', '.join(_withheld)}. Vouched for, it would have cleared "
                f"them. To vouch for one, copy its file into "
                f"$XDG_CONFIG_HOME/hypergumbo/taint_sanitizers.d/ and delete "
                f"its `provenance: community` line; the verdict will then "
                f"carry the user-supplied-sanitizer caveat instead."
            ),
        })
    if withheld_community_summaries:
        violated_caveats.append({
            "kind": CAVEAT_WITHHELD_COMMUNITY_SUMMARY,
            "entries": sorted(withheld_community_summaries),
            "detail": (
                f"This run calls function summaries from a COMMUNITY "
                f"catalogue file that would end a taint branch -- "
                f"{', '.join(sorted(withheld_community_summaries))} -- and "
                f"hypergumbo does not let an unmaintained row remove a "
                f"finding, so the walk kept those branches open. "
                f"Run-scoped: it names every such summary the run's call "
                f"graph reaches, which may include one no reported flow "
                f"crossed. To vouch for one, copy its file into "
                f"$XDG_CONFIG_HOME/hypergumbo/function_summaries.d/ and delete "
                f"its `provenance: community` line."
            ),
        })
    _withheld_trust = sorted(set(withheld_community_trust) & {
        p for v in violations for p in v.sink_primitives
    })
    if _withheld_trust:
        violated_caveats.append({
            "kind": CAVEAT_WITHHELD_COMMUNITY_TRUST,
            "entries": _withheld_trust,
            "detail": (
                f"These flow(s) reach a sink a COMMUNITY catalogue file "
                f"declares trust_level: trusted, which hypergumbo ships "
                f"without maintaining and does not credit: "
                f"{', '.join(_withheld_trust)}. Vouched for, it would have "
                f"set them aside. To vouch for one, copy its file into "
                f"$XDG_CONFIG_HOME/hypergumbo/taint_sinks.d/ and delete its "
                f"`provenance: community` line."
            ),
        })
    if _choice_sources:
        violated_caveats.append({
            "kind": CAVEAT_CHOICE_SHAPED_SOURCE,
            "entries": _choice_sources,
            "detail": (
                f"{len(_choice_rows)} of this claim's evidence rows are "
                f"rooted at a source whose value the far side CHOSE from a "
                f"constrained set rather than authored: "
                f"{', '.join(_choice_sources)}. Such a flow can only ever be a "
                f"SELECTION finding, never an injected payload, and hypergumbo "
                f"does not model the distinction. DECLARED BLINDNESS, "
                f"2026-09-13, declined on measurement rather than overlooked: "
                f"a per-row value_shape field was sized on a 23-repository "
                f"cohort sampled deliberately for this property and 2 of 568 "
                f"findings (0.35%) were choice-shaped, against a 5% threshold "
                f"fixed before the number existed -- so it is not a per-row "
                f"field. Read source_primitives on the evidence row to see "
                f"which flows these are."
            ),
        })

    return ClaimVerdict(
        claim_id=claim.id,
        claim_text=claim.text,
        verdict="violated",
        evidence_count=len(violations),
        evidence=[
            _flow_evidence_dict(v)
            for v in distinct_violations[:_MAX_EVIDENCE_ROWS]
        ],
        details=(
            f"{_followed_details(distinct_violations, wording)}{excluded_clause}"
            if wording is not None and all(v.value_route for v in distinct_violations)
            else
            f"{len(violations)} unsanitized {tf.source_taint} flow(s)"
            f"{distinct_clause}{pair_clause} "
            f"to {tf.prohibited_sink_zone} zone "
            f"[{tf.source_taint} confidence: {confidence_clause}] "
            f"[origins: {origins_clause}]: "
            f"{paths_desc}{suffix}{excluded_clause}"
        ),
        excluded_flows=excluded_flows,
        flow_origins=flow_origins,
        analysis_methods=analysis_methods,
        sanitized_flows=sanitized_flows,
        resource_naming_flows=resource_naming_flows,
        trusted_sink_flows=trusted_sink_flows,
        command_line_flows=command_line_flows,
        caveats=violated_caveats,
    )


def _require_coverage_to_confirm(
    verdict: ClaimVerdict,
    blind_reason: str | None,
    opaque_sites: list[str] | None = None,
) -> ClaimVerdict:
    """Downgrade a ``confirmed`` verdict the analysis did not earn.

    ONE RULE, ONE PLACE, applied to every constraint kind on the way out of
    :func:`verify_claims`: *a claim may only be confirmed if the analysis
    could actually look*. A ``violated`` verdict is untouched — finding
    something is trustworthy regardless of coverage; it is the CLEAN result
    that depends on having looked.

    THE DEFECT THIS PREVENTS: a PHP file doing
    ``file_put_contents("/tmp/out", $_GET['payload'])`` would read
    ``confirmed`` at exit 0 for the claim "untrusted input must not reach the
    filesystem", because PHP has no taint catalogue and "no flows found"
    would be reported as "no flows exist". The boundary constraint kinds
    refuse to confirm a blind analysis (WI-kajil / INV-bitig), and taint
    claims get the same rule here rather than a stderr note asking the READER
    to apply it by hand, which no CI gate and no hurried human does.

    This is a backstop, not the only check. ``verify_claim`` keeps its own
    per-kind coverage tests because they produce a better-worded reason; this
    catches any constraint kind that has none, including kinds added later.
    """
    # CONFIRMING_VERDICTS, not ``== "confirmed"``. Blindness DOMINATES a
    # caveat: "the analysis could not look" is a strictly worse state than
    # "the analysis looked and leaned on an unverifiable input", so a caveated
    # verdict must fall all the way to ``inconclusive`` rather than surviving
    # as a qualified pass. Testing the literal here would let the fourth
    # verdict value (INV-pojib) punch a hole through this gate.
    if verdict.verdict not in CONFIRMING_VERDICTS or not blind_reason:
        return verdict
    # ADR-0016 §4. When the incompleteness is
    # NAMED OPAQUE LAUNCH SITES and nothing else, the honest verdict is a
    # QUALIFIED one rather than a withheld one — the caller passes
    # ``opaque_sites`` only when ``BoundaryCoverage.qualifying_only`` held, so
    # the sole-blocker test is not re-derived here.
    #
    # THE CAVEAT IS APPENDED, NEVER ASSIGNED. A taint verdict can already
    # carry INV-pojib's user_supplied_sanitizer kind, and the self-proof is
    # exactly that case — it declares a zone-barrier sanitizer AND shells out
    # to git. Overwriting would be the one-slot last-writer-wins class
    # (INV-virat) reappearing inside the caveat list itself.
    #
    # ``replace``, NEVER A FIELD-BY-FIELD REBUILD (WI-simiv). A rebuild that
    # names the fields to carry forgets some, and a downgraded verdict would
    # then say "1 flow(s) ... pass through a sanitizer" in ``details`` with
    # ``"sanitized_flows": 0`` beside it. The gate changes the verdict, the
    # details and the caveats; everything else is carried by construction,
    # including a field added later.
    if opaque_sites:
        return replace(
            verdict,
            verdict="confirmed_with_caveats",
            caveats=_merge_caveat(
                verdict.caveats, _opaque_boundary_caveat(opaque_sites),
            ),
        )
    return replace(
        verdict,
        verdict="inconclusive",
        # CARRY THE CAVEATS. Dropping them would make every caveat the
        # confirmed path had raised vanish the moment coverage downgrades the
        # verdict — the structured disclosure would disappear for exactly the
        # verdicts that are least certain, while the prose survives in
        # `details`. A programmatic consumer reading `caveats` must be able to
        # tell an unqualified inconclusive from one carrying an
        # untyped-receiver or sink-before-source disclosure.
        caveats=verdict.caveats,
        details=(
            f"{verdict.details} NOT CONFIRMED: {blind_reason}. Absence of "
            f"evidence here is not evidence of absence."
        ),
    )


def _withhold_for_tainted_evaluation(
    label: str,
    findings: Sequence[Any],
    reason: str,
    opaque: list[str],
) -> tuple[str, list[str] | None]:
    """A taint claim may not be QUALIFIED past an evaluation site its own data reaches.

    INV-dudal. An opaque evaluation site (``eval``, ``document.write``) may
    qualify a clean verdict because, in general, what the evaluated code or the
    written markup does is merely unseen. That stops being "merely" when the
    analysis has FOUND an unsanitized flow of this claim's label INTO the site:
    ``location.hash -> document.write`` under "untrusted input is never
    evaluated as code" is a DOM-XSS shape, and the markup's ``<script>`` is the
    very thing the claim forbids -- the flow is just filed under the
    ``dom_injection`` zone, not the claim's. Qualifying that verdict would put a
    caveat where a refusal belongs, so the qualification is withdrawn and the
    verdict stays ``inconclusive``, naming the sites.

    EVERY unsanitized flow of the label counts, including one a claim would
    exclude as non-production (WI-bifob): this only ever withholds, and a
    narrower population would be a reason to qualify that nobody checked.

    Matched by SITE NAME against the opaque list's evaluation entries, so a
    second ``document.write`` the flow does not reach is withheld too -- the
    withholding direction. Launch sites are deliberately not consulted: their
    qualification is ADR-0016 §4's, and this does not touch it.

    Returns the ``(reason, opaque)`` pair for :func:`_require_coverage_to_confirm`;
    ``opaque`` is ``None`` when the qualification is withdrawn.
    """
    evaluations = set(opaque) & _evaluation_site_names()
    if not evaluations:
        return reason, opaque
    # A collapsed row stands for every sink in its group (WI-kufos), and
    # ``sink_primitives`` spells each one ``_qualify``-style, so it is mapped
    # back to the site spelling the opaque list uses.
    spelled = _evaluation_site_spellings()
    reached = sorted({
        spelled[p]
        for f in findings
        if f.taint_label == label and not f.sanitized
        for p in f.sink_primitives if p in spelled
    } & evaluations)
    if not reached:
        return reason, opaque
    return (
        f"{reason}; and {label} data reaches {len(reached)} of those "
        f"site(s) ({_render_capped_names(reached)}), so what the analysis "
        f"cannot see there is this claim's own data being evaluated",
        None,
    )


@dataclass(frozen=True)
class ScopedBlindness:
    """The taint blindness verdict for one source label, scoped (WI-rusil).

    Built by ``cmd_verify_claims`` only for a label a PROJECT catalogue
    declares in specific languages (a built-in label can start in any language,
    so it keeps the repo-wide answer). ``not_counted`` lists the no-catalogue
    languages the scoping set aside, so the verdict can say so: this narrows a
    safety gate, and a narrowing nobody can see is how a gate goes vacuous.
    """

    reason: Optional[str]
    opaque_sites: list[str]
    not_counted: list[str]
    origin_languages: list[str]


def _disclose_scoped_blindness(
    verdict: ClaimVerdict, label: str, scoped: ScopedBlindness,
) -> ClaimVerdict:
    """Append which no-catalogue languages were not counted, and why."""
    if not scoped.not_counted:
        return verdict
    return replace(verdict, details=(
        f"{verdict.details} Language(s) with no taint catalogue "
        f"({', '.join(scoped.not_counted)}) were not counted against this "
        f"claim: its source label '{label}' is declared only in "
        f"{', '.join(scoped.origin_languages) or 'no language'}, so a flow it "
        f"forbids cannot START there, and no call edge enters them from code a "
        f"flow can be in. A flow that crosses into them "
        f"does so through a subprocess launch or a network or IPC call, which "
        f"the sink zones of those names judge."
    ))


def verify_claims(
    claims: list[Claim],
    boundary_map: BoundaryMap,
    taint_findings: list | None = None,
    coverage: Optional[BoundaryCoverage] = None,
    include_non_production: bool = False,
    blind_reason: str | None = None,
    blind_opaque_sites: list[str] | None = None,
    displaced_sinks: Mapping[str, Sequence[Any]] | None = None,
    displaced_sources: Mapping[str, Sequence[Any]] | None = None,
    credited_user_summaries: "AbstractSet[str] | None" = None,
    withheld_community_summaries: "Sequence[str]" = (),
    withheld_community_trust: "Sequence[str]" = (),
    blind_by_source_taint: Mapping[str, ScopedBlindness] | None = None,
    sink_zone_gaps: Mapping[tuple[str, str], SinkZoneGap] | None = None,
    followed_wording: "Mapping[tuple[str, str], ZoneWording] | None" = None,
    unmatched_user_rows: Sequence[Any] = (),
    unfollowed_escapes: Sequence[Any] = (),
    unseeded_ingress: Sequence[str] = (),
    unseeded_ingress_boundary: Sequence[str] | None = None,
    withheld_flows: Sequence[Any] = (),
) -> list[ClaimVerdict]:
    """Verify all claims against boundary map and/or taint-flow findings.

    Claims with ``constraint_taint_flow`` are verified against taint findings.
    Claims with boundary constraints are verified against the boundary map.

    Args:
        claims: List of claims to verify.
        boundary_map: The I/O boundary map to check against.
        taint_findings: Optional list of TaintFlowFinding objects.
        coverage: Boundary-analysis coverage signal, passed to BOTH arms.
            Boundary claims consume it as WI-kajil intended; taint claims read
            only its clean-path disclosures (untyped receivers, deferred
            crossings, the run-wide blindness signals; INV-nuhun) and keep
            their own unsupported-language signal (INV-javam) for the
            blindness question. Both arms read it so that one invocation
            cannot disclose an untyped receiver by name on a boundary verdict
            and pass over it in silence on a taint verdict.
        include_non_production: Count test/fixture/migration-sourced taint
            flows against taint claims (WI-bifob). Default False; excluded
            flows are disclosed per-verdict in ``excluded_flows``. Boundary
            claims are unaffected.
        blind_by_source_taint: Per source label, a claim-scoped replacement
            for ``blind_reason`` / ``blind_opaque_sites`` (WI-rusil). A taint
            claim whose label is absent uses the repo-wide pair.
        sink_zone_gaps: Per ``(source_taint, prohibited_sink_zone)``, what the
            claim's sink zone cannot see in the languages present (INV-pivam);
            applied after the coverage gate by :func:`_apply_sink_zone_gap`.
        followed_wording: ``(label, zone)`` -> how to word a verdict the C++
            value walk decided (``cxx_value_flow.ValueFlowReport``).
        unfollowed_escapes: :class:`taint.UnfollowedEscape` records from
            :func:`taint.find_unfollowed_escapes`; a clean taint verdict whose
            label has one is withheld (INV-nohob,
            :func:`_withhold_for_unfollowed_escapes`).
        withheld_flows: :class:`taint.WithheldFlow` records -- flows the §3a
            walk withheld (WI-buzup); a clean taint verdict whose source label
            and sink zone match one is withheld
            (:func:`_withhold_for_unmodeled_alias`).
        unseeded_ingress: :func:`unseeded_ingress_handlers` of the run's
            entrypoints; a ``net_recv`` boundary verdict and an
            ``untrusted_input`` taint verdict state it, and a clean one is
            withheld (WI-fuzik, :func:`_withhold_for_unseeded_ingress`).
        unseeded_ingress_boundary: the boundary arm's own list (WI-sosov):
            a handler whose request PARAMETER the taint walk seeds is
            represented for the taint arm and still unrepresented for the
            boundary arm, since no ``net_recv`` crossing stands behind it.
            ``None`` means the one list serves both arms.

    Returns:
        List of ClaimVerdict objects, one per claim.
    """
    verdicts: list[ClaimVerdict] = []
    for claim in claims:
        reason, opaque = blind_reason, blind_opaque_sites
        scoped: ScopedBlindness | None = None
        if claim.constraint_taint_flow is not None and blind_by_source_taint:
            scoped = blind_by_source_taint.get(claim.constraint_taint_flow.source_taint)
            if scoped is not None:
                reason, opaque = scoped.reason, scoped.opaque_sites
        if claim.constraint_taint_flow is not None:
            verdict = verify_taint_claim(
                claim, taint_findings or [],
                include_non_production=include_non_production,
                displaced_sinks=displaced_sinks,
                displaced_sources=displaced_sources,
                coverage=coverage,
                credited_user_summaries=credited_user_summaries,
                withheld_community_summaries=withheld_community_summaries,
                withheld_community_trust=withheld_community_trust,
                followed_wording=followed_wording,
                unmatched_user_rows=unmatched_user_rows,
            )
        else:
            verdict = verify_claim(claim, boundary_map, coverage=coverage)
        # Single coverage gate for EVERY constraint kind — see
        # _require_coverage_to_confirm. Applied here rather than at each
        # branch so a constraint kind added later cannot ship unable to
        # distinguish "looked and found nothing" from "did not look".
        if claim.constraint_taint_flow is not None and reason and opaque:
            reason, opaque = _withhold_for_tainted_evaluation(
                claim.constraint_taint_flow.source_taint, taint_findings or [],
                reason, opaque,
            )
        verdict = _require_coverage_to_confirm(verdict, reason, opaque)
        tf = claim.constraint_taint_flow
        if tf is not None and sink_zone_gaps:
            gap = sink_zone_gaps.get((tf.source_taint, tf.prohibited_sink_zone))
            if gap is not None:
                verdict = _apply_sink_zone_gap(verdict, gap)
        if tf is not None and unfollowed_escapes:
            verdict = _withhold_for_unfollowed_escapes(
                verdict, tf.source_taint, unfollowed_escapes, include_non_production,
            )
        if tf is not None and withheld_flows:
            verdict = _withhold_for_unmodeled_alias(
                verdict, tf.source_taint, tf.prohibited_sink_zone, withheld_flows,
                include_non_production,
            )
        # BOTH ARMS (INV-fogum): the taint arm by its label, the
        # boundary arm by its boundary -- each with ITS list (WI-sosov): a
        # handler whose request parameter the taint walk seeds is represented
        # for the taint arm and still unrepresented for the boundary arm.
        arm_handlers = (
            unseeded_ingress if tf is not None
            else (
                unseeded_ingress_boundary
                if unseeded_ingress_boundary is not None else unseeded_ingress
            )
        )
        if arm_handlers:
            verdict = _withhold_for_unseeded_ingress(
                verdict,
                tf.source_taint if tf is not None else claim.constraint_boundary or "",
                arm_handlers,
            )
        if scoped is not None and claim.constraint_taint_flow is not None:
            verdict = _disclose_scoped_blindness(
                verdict, claim.constraint_taint_flow.source_taint, scoped,
            )
        if coverage is not None:
            verdict = _disclose_untraced_vouch(verdict, coverage)
        verdicts.append(verdict)
    return verdicts


def _disclose_untraced_vouch(
    verdict: ClaimVerdict, coverage: BoundaryCoverage,
) -> ClaimVerdict:
    """Say that a clean verdict rests on a grant for code nobody traced.

    WI-pogar, ADR-0016 §7: a ``module_completeness`` grant an operator loaded
    from an overlay is a deliberate, dated vouch, so it may still turn a call
    into untraced dependency source into an examined negative -- refusing it
    would leave no way to confirm anything for a repo with dependencies, the
    case the key exists for. What it may not do is leave the verdict reading
    as though the dependency had been analysed. So the verdict category and
    exit code are unchanged and ``details`` names the modules.

    Applied AFTER the coverage gate, in the one loop both arms leave through,
    and only to a CONFIRMING verdict: a violated or withheld one does not rest
    on the grant.
    """
    if verdict.verdict not in CONFIRMING_VERDICTS:
        return verdict
    if not coverage.untraced_vouched_grants:
        return verdict
    named = "; ".join(
        f"{lang}: {', '.join(mods)}"
        for lang, mods in sorted(coverage.untraced_vouched_grants.items())
    )
    return replace(verdict, details=(
        f"{verdict.details} Rests on an overlay's module_completeness grant "
        f"for module(s) whose source this analysis did not read ({named}): "
        f"the dependency source was not traced -- the grant, not a trace, "
        f"vouches for their I/O."
    ))
