# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command-line interface for hypergumbo.

This module provides the main entry point for the hypergumbo CLI, handling
argument parsing and dispatching to the appropriate command handlers.

How It Works
------------
The CLI uses argparse with subcommands for different operations:

- **sketch** (default): generate a token-budgeted Markdown overview.
- **survey**: run the full analysis and output the survey JSON (behavior map).
  ``run`` is a deprecated alias kept for one minor-version window (ADR-0042).
- **Graph queries**: ``slice`` (subgraph from an entry point), ``search``,
  ``routes``, ``explain``, ``symbols``, ``compact``, ``io-boundaries``,
  ``verify-claims``, ``repeat-finder``, ``dead-code-maybe``, ``test-coverage``.
- **History**: ``jank`` (churn over the first-parent commit history, joined
  to a survey's complexity, readability band, callers and untested functions
  when one is given or cached, ADR-0065).
- **Introspection**: ``catalog`` (analysis passes), ``catalog-inventory``,
  ``config``, ``cache-status`` / ``cache-clear``.
- **Setup**: ``build-grammars`` (Lean/Wolfram/Circom), ``install-gitleaks`` /
  ``uninstall-gitleaks``, ``install-backend`` (a type-checker backend and what
  it needs, pinned, in hypergumbo's own folder), ``install-rust-analyzer`` /
  ``uninstall-rust-analyzer`` (SCIP-backed Rust backend, WI-dotud), ``install-embeddings`` /
  ``uninstall-embeddings``, ``add-extras`` / ``remove-extras``,
  ``init-catalogs`` (scaffold the user catalogue channels, ADR-0047),
  ``trust-backend`` (record a per-repo backend opt-in, ADR-0045),
  ``trust-catalogues`` (record a per-repo opt-in to the repository's own
  catalogue data, ADR-0061),
  ``backend-agreement`` (measure two backends' agreement from an
  artifact's provenance slot, ADR-0057 §5).

The authoritative set is derived from the parser itself —
``_registered_subcommands(build_parser())`` — not a hand-maintained literal.

When no subcommand is given, sketch mode is assumed. This makes the
common case (`hypergumbo .`) as simple as possible.

The `survey` command (``run_survey``) builds the unified behavior map in
this order:

0. **Indexing** (ADR-0004): one ``FileIndex`` walk shared by profile
   detection, the analyzers and the linkers. Installed dependency source
   (Mix ``deps/``, ``node_modules/``, virtualenv ``site-packages``,
   package-manager ``vendor/``, ``Pods/``) is skipped unless ``--trace-deps``
   (sketch/survey/slice) or the ``trace_deps`` config key opts back in. The
   skip is disclosed on stderr and in
   ``supply_chain_summary.installed_deps_skipped``; generated output
   recognised by the tool that writes it (``target/`` beside ``Cargo.toml``,
   ``site/`` beside ``mkdocs.yml``, ...) is always skipped and disclosed the
   same way, in ``generated_output_skipped``, as are files the VCS ignores
   and HEAD does not track, in ``vcs_ignored_skipped``. Before the walk the
   test-input directories the repository's own ``.hypergumbo.toml``
   declares (``test_input_dirs``) are installed for the run, so the test
   predicates classify their files as test input; when that file exists the
   declaration is disclosed on stderr and in
   ``supply_chain_summary.declared_test_inputs``. ``main`` installs the
   per-command ``--trace-deps`` override (``set_trace_deps_override``) and
   clears it on every exit path.
1. **Analyzers** run independently across 100+ languages
   (``run_all_analyzers``). Cross-file usage-context references are then
   resolved (``resolve_deferred_symbol_refs``) and every id and path is made
   repo-relative (``_relativize_ir_paths``).
2. **Producer merge** (ADR-0057 §3, ``merge_producer_records``): when two
   producers analyzed the same declarations (tree-sitter ``rust`` with the
   SCIP ``rust_analyzer`` arm, ``python`` with ``scip_python``,
   ``javascript`` with ``scip_typescript``, or ``java`` and ``kotlin`` with
   ``scip_java``), their
   records fold into one symbol per declaration. A producer with no merge
   declaration is refused, not passed through.
3. **Framework enrichment** (ADR-3aaa): ``refine_frameworks`` checks
   manifest-detected frameworks against import edges, ``enrich_symbols``
   attaches YAML-pattern concepts (route, model, ...), and
   ``materialize_route_symbols`` / ``expand_class_based_view_routes`` mint
   route-marker symbols for the route linkers to connect.
4. **Linkers** run after all analyzers complete, to recover edges the
   per-file analyzers could not see (``run_all_linkers``). Per ADR-3bbb they
   span four subcategories — Protocol, Bridge, Framework and Infrastructure —
   and only Bridge is language-pair; plenty of registered linkers
   (``argparse_dispatch``, ``django_orm_dispatch``, ...) recover edges
   *within* one language. Afterwards synthetic identities are reconciled
   (``dedup_logical_synthetic_identities`` and siblings), duplicate edges and
   self-loops are dropped (``deduplicate_edges``), and structural
   fingerprints are stamped (``stamp_symbol_fingerprints``).
5. **Supply-chain classification** (``_classify_symbols``) sets each
   symbol's tier; route-bearing tier-4 symbols are then promoted to tier 1.
6. **Tier filtering** drops supply-chain tier 4 (derived) symbols unless
   ``--max-tier`` says otherwise, then **noise filtering** drops non-code
   node kinds (docs, config, CSS structure; ``is_noise_symbol``) and their
   edges unless ``--include-docs``.
7. **Boundary synthesis** (``create_boundary_nodes``) runs after both
   filters, collapsing dangling external references into boundary symbols
   and remapping the edges that pointed at them. Symbols are then ranked
   (``rank_symbols``), which fixes the output node order.
8. ``finalize()`` is the single pre-serialization reconcile point
   (ADR-0043 §6): it runs once the node and edge set is final. Metrics,
   entrypoints and ``request_ingress`` (every request handler, taken before
   the entrypoint rank floor and cap; read by verify-claims' unseeded-ingress
   disclosure) are added to the map after it, then the per-handler slices of
   step 9 are written, then ``supply_chain_summary`` is added.
9. **Side outputs**: budget-tier files (``--budgets``), per-handler forward
   slices in ``<stem>.slices/`` next to the map (``_emit_handler_slices``,
   which also indexes each slice in the map's ``features`` array),
   and a ``sketch_precomputed`` block embedded in the map so a later
   ``sketch`` can skip recomputing its inputs. ``--compact`` then replaces
   the main output with its compact projection.
10. **Stderr summaries**: validator violations, silent / skipped /
    unaccounted passes, and falsified pass dependencies (``emit_*`` calls
    just before the write).

After a survey, ``cmd_run`` evicts stale cache entries
(``_maybe_evict_cache``, never the entry just written) before reporting the
cache footprint.

``--backend {tree-sitter,rust-analyzer,scip-python,scip-typescript,scip-java}``
is a global flag.
``main`` accepts it in any position relative to the subcommand, in both the
``--backend X`` and ``--backend=X`` forms, strips it from argv
(``_strip_backend_flag``, which rejects a missing or unknown value with exit
2, since argparse never sees the stripped flag), and resolves it once the
command line is parsed and the run's root is declared, before the command
runs (``_apply_backend_choice``, called from ``_dispatch``; a usage error
therefore exits 2 before the backend is checked). A
backend whose integration package or binary is missing exits with an error
right there instead of silently falling back to tree-sitter; the resolved
choice reaches the analyzer registry's backend gate through its environment
variable. The flag may be repeated, one backend each; ``tree-sitter`` beside
another is exit 2. Before a command that analyses, ``_dispatch`` makes sure
rust-analyzer and scip-java, which run the repository's code, have an answer
(``backend_consent``): it asks at a terminal, and without one exits 2.

``main`` also normalises the rest of argv and is the exit-code chokepoint.
``--debug`` is stripped and honoured in any position. A first token that is
neither a subcommand nor path-like (no separator, no leading ``.``/``~``, not
on disk) exits 2 with a did-you-mean suggestion instead of falling through to
sketch. The positional path and ``--path`` collapse into ``args.path``, and
giving both exits 2. Before anything can start a program, ``main`` declares
the run's analysis root, the repository holding the directory the command
names (``tool_path.set_analysis_root``), and restores it on every exit path.
A path it cannot resolve (a symlink loop, ``_unresolvable_path``) exits 2 in
one line. ``main`` asks nothing after a command: ADR-0047 ruling
9's one-time offer of repo-tier overlay examples is made by ``init-catalogs``
alone (``_maybe_offer_repo_tier_examples``). ``CatalogueError`` and
``SubstrateError`` exit 2 with the loader's message, a broken pipe on stdout
or stderr exits 141 quietly (``EXIT_BROKEN_PIPE``) wherever it happens, argparse's ``--help`` and usage
errors included: both streams are flushed before ``main`` returns and a dead
one is pointed at /dev/null, so the interpreter's shutdown flush cannot turn
it into 120. A run that runs out of memory (``MemoryPressureError`` from the
guard between an analyzer's files, or a ``MemoryError``) stops with one
message naming the pass, the file and the numbers, and exits 75
(``EXIT_OUT_OF_MEMORY``), writing no map. An ``OSError`` that is a condition
of the machine (a full disk, an exceeded quota, a read-only file system, a
refused permission: ``_ENVIRONMENT_CONDITIONS``) prints the condition, the
path when the error carries one and a line saying it is not a bug, and exits
74 (``EXIT_ENVIRONMENT``); the same condition met at the final flush of
stdout or stderr (``sketch . > /dev/full``) answers 74 as well, with the
stream pointed at /dev/null. Ctrl-C prints one line and exits 130
(``EXIT_INTERRUPTED``). Any other exception prints
"internal error" and exits 70 (``EXIT_INTERNAL_ERROR``; re-raised under
``--debug``). None of these codes is one a command answers with, so 1 never
means a crash (WI-nidun). Every
``--input`` command reads its map through ``survey_io.load_substrate``,
which raises ``SubstrateError`` for a path that is missing, a directory or
unreadable.

``verify-claims`` is orchestrated here as well (``cmd_verify_claims`` and its
helpers). I/O overlays stack in ascending precedence: the user's
``io_primitives.d/``, then user config (``config.toml``), then the project's
``.hypergumbo.toml`` overlays, loaded only on opt-in (``--in-repo-catalogues``
or a ``trust-catalogues`` grant), then the claims file's ``extra_catalogs``,
then ``--io-primitives``. ``--no-default-overlays`` drops the
community-provenance files (ADR-0061). Taint claims run per language over the
DDG-backed or structural propagator. A taint-blindness check (a language with
no catalogue, or a catalogued language that emitted no call edges) supplies
the reason the verdict layer uses to report a would-be ``confirmed`` as
``inconclusive``. The exit code (``verify_claims.EXIT_*``) is 0 when every
claim is confirmed, 1 when any is violated, 2 for bad input refused before
any verdict (an empty claims file included), 3 when any is
``confirmed_with_caveats`` and none violated or inconclusive, and 4 when any
is inconclusive and none violated; 70, 75 and 141 come from ``main``.

``dead-code-maybe`` is implemented here too (``cmd_dead_code_maybe`` and its
helpers ``production_callables``, ``_bfs_reachable`` and
``_compute_cross_language_hits``): production callables minus a BFS over
``_REACHABILITY_EDGE_TYPES`` edges plus five walk-only hops (class to
initializer for each constructed class, constructed type to each member
the language runs on its values, ``runs_with_type_hops``, container to the
code anchored on it, ``anchor_execution_edges``, holder to a callable it
holds as a value, ``value_reference_hops``, and caller to every overload of
one callable an unresolved call tied among, ``tied_overload_hops``), from
the ``--seeds`` set (plus ``view_func`` dispatch handlers), after which three false-positive demoters drop symbols in
generated files, methods reached by inheritance dispatch, and candidates
whose name appears in at least ``--cross-lang-threshold`` other-language
files. A second walk also steps from the caller of each unresolved call onto
the callables its facts admit (``unresolved_call_hops``); a candidate that
walk reaches is listed apart, not reported. An unreached callable is a candidate only if the run holds a call
edge onto some callable of its language and kind (``call_evidence_groups``);
the others are withheld and listed apart, with their groups. A callable a
runtime calls with no call the tree spells (the symbol fact
``called_by_runtime``) is withheld too, listed in
``called_by_runtime_withheld``. What only
withheld code reaches (from a cross-language demotion, an override of a
reached method, a group with no call evidence or a callable a runtime
calls) is withheld with it, in
``withheld_reached_from_withheld``, with the rules it hangs from. The
candidates are listed most confident first (``dead_code_structure``: roots
before what hangs off them, fewest name mentions first), each carrying its
``hangs_off`` roots and ``name_mentions``.

Why This Design
---------------
- Subcommand dispatch keeps each operation isolated and testable
- Default sketch mode optimizes for the common "quick overview" use case
- run_survey() is separate from cmd_run() for testability
- Read commands (slice, search, explain, ...) work from a persisted survey:
  they reload it via ``survey_io.load_substrate`` (through
  ``_load_command_substrate``, which also puts the map's declared test
  inputs into effect for the rest of the command; ``_restores_declaration``
  takes them out again on exit) and, where they need IR
  objects, rehydrate it with ``Symbol.from_dict`` / ``Edge.from_dict``
  (``_edge_from_dict`` is a thin wrapper), and ``_get_or_run_analysis`` runs a
  survey first on a cache miss. There are two exceptions to the rehydration.
  ``io-boundaries`` and ``verify-claims`` rebuild edges through a six-field
  facade (``_rehydrate_io_boundary_edges``) that keeps ``meta`` and
  ``dst_ref`` for the boundary classifier. ``dead-code-maybe`` builds its
  entrypoint-detection Symbols by hand from nine
  fields (keeping ``discovery_language``, which entrypoint ranking reads
  through ``host_language``, and dropping the rest, ``supply_chain_tier``
  and ``modifiers`` among them), and only its
  edges go through ``Edge.from_dict``. ``jank`` never runs a survey on a
  miss: it joins the one ``--input`` names or the cached one
  (``_discover_input_file``), and without either it reports churn alone.
  ``sketch`` is the exception to the reload: the CLI reads a survey only
  with ``--input``; otherwise
  ``sketch.py`` finds the cached survey itself and runs a survey only on a
  cache miss. The ``--minimal`` flag (``_add_minimal_argument``) on the
  ``_get_or_run_analysis`` commands skips that auto-survey's side outputs
  (budget tiers, handler slices, ``sketch_precomputed``); it has no effect
  when a cached survey is reused.
"""
import argparse
import gc
import functools
import json
import math
import errno
import os
import resource
import shutil
import subprocess  # nosec B404 - subprocess needed for pip commands
import sys
from collections import Counter
from collections.abc import Collection, Set as AbstractSet
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    cast,
    Dict,
    Final,
    Iterable,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    TypeVar,
)

from rich.table import Table

from . import __version__, run_status
from .analyze.all_analyzers import run_all_analyzers
from .analyze.base import (
    dedup_logical_synthetic_identities,
    is_exported_from_modifiers,
    populate_synthetic_class_b_identity,
    split_within_file_stable_id_collisions,
    widen_route_stable_ids,
)
from .axis_meta_keys import call_family_edge_types
from .candidates import every_site_tied, of_one_callable
# The construction pairs the walks read (INV-rolok, WI-satal, WI-jatob).
# ``initializer_hops`` is also bound as ``_construction_initializer_edges``,
# the name the dead-code tests import.
from .construction import construction_calls, runs_with_type_hops
from .construction import initializer_hops as _construction_initializer_edges
from .survey_io import (
    CANONICAL_SURVEY_FILENAME,
    SubstrateError,
    find_survey_in_dir,
    load_substrate,
)
from .yaml_catalogs import CatalogueError
from .catalog import get_default_catalog, is_available, suggest_passes_for_languages
# finalize() is the single pre-serialization reconcile point (ADR-0043 §6).
# _relativize_ir_paths belongs to finalize sub-step 1; it is imported here for
# run_survey's two calls (Phase B, and again after the linkers).
from .finalize import FinalizeContext, _relativize_ir_paths, finalize
from .linkers.registry import LinkerContext, run_all_linkers
from .pass_metadata import build_pass_metadata
from .pipe_console import PipeConsole
from .pass_clock import PassClock
from .pass_silence import silence_reason_for_candidates
from .safety_zones import (
    SafetyZoneViolation,
    cache_mkdir,
    cache_rename,
    cache_rmtree,
    cache_unlink,
    cache_write,
    cache_write_zip,
    tmp_artifact_rmtree,
    user_out_mkdir,
    user_out_open_json_dump,
    user_out_write,
)
# Import linker modules to trigger @register_linker decoration (side effect imports)
import hypergumbo_core.linkers.argparse_dispatch as _argparse_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.caddy_module_dispatch as _caddy_module_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.cgo as _cgo_linker  # noqa: F401
import hypergumbo_core.linkers.containment as _containment_linker  # noqa: F401
import hypergumbo_core.linkers.database_query as _database_query_linker  # noqa: F401
import hypergumbo_core.linkers.di_resolution as _di_resolution_linker  # noqa: F401
import hypergumbo_core.linkers.dependency as _dependency_linker  # noqa: F401
import hypergumbo_core.linkers.event_sourcing as _event_sourcing_linker  # noqa: F401
import hypergumbo_core.linkers.graphql as _graphql_linker  # noqa: F401
import hypergumbo_core.linkers.graphql_resolver as _graphql_resolver_linker  # noqa: F401
import hypergumbo_core.linkers.graphql_sdl as _graphql_sdl_linker  # noqa: F401
import hypergumbo_core.linkers.go_cobra as _go_cobra_linker  # noqa: F401
import hypergumbo_core.linkers.go_memberlist as _go_memberlist_linker  # noqa: F401
import hypergumbo_core.linkers.grpc as _grpc_linker  # noqa: F401
import hypergumbo_core.linkers.http as _http_linker  # noqa: F401
import hypergumbo_core.linkers.ipc as _ipc_linker  # noqa: F401
import hypergumbo_core.linkers.ipdl_actor as _ipdl_actor_linker  # noqa: F401
import hypergumbo_core.linkers.jni as _jni_linker  # noqa: F401
import hypergumbo_core.linkers.lua_ffi as _lua_ffi_linker  # noqa: F401
import hypergumbo_core.linkers.message_queue as _message_queue_linker  # noqa: F401
import hypergumbo_core.linkers.napi as _napi_linker  # noqa: F401
import hypergumbo_core.linkers.openapi as _openapi_linker  # noqa: F401
import hypergumbo_core.linkers.otp as _otp_linker  # noqa: F401
import hypergumbo_core.linkers.beam_behaviour as _beam_behaviour_linker  # noqa: F401
import hypergumbo_core.linkers.phoenix_ipc as _phoenix_ipc_linker  # noqa: F401
import hypergumbo_core.linkers.route_handler as _route_handler_linker  # noqa: F401
import hypergumbo_core.linkers.rust_c_ffi as _rust_c_ffi_linker  # noqa: F401
import hypergumbo_core.linkers.subprocess_cli as _subprocess_linker  # noqa: F401
import hypergumbo_core.linkers.swift_objc as _swift_objc_linker  # noqa: F401
import hypergumbo_core.linkers.websocket as _websocket_linker  # noqa: F401
import hypergumbo_core.linkers.inheritance as _inheritance_linker  # noqa: F401
import hypergumbo_core.linkers.inherited_calls as _inherited_calls_linker  # noqa: F401
import hypergumbo_core.linkers.js_module as _js_module_linker  # noqa: F401
import hypergumbo_core.linkers.orm as _orm_linker  # noqa: F401
import hypergumbo_core.linkers.pyffi as _pyffi_linker  # noqa: F401
import hypergumbo_core.linkers.ruby_ffi as _ruby_ffi_linker  # noqa: F401
import hypergumbo_core.linkers.type_hierarchy as _type_hierarchy_linker  # noqa: F401
import hypergumbo_core.linkers.vue_component as _vue_component_linker  # noqa: F401
import hypergumbo_core.linkers.view_template as _view_template_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_django as _view_template_django_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_phoenix as _view_template_phoenix_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_spring as _view_template_spring_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_laravel as _view_template_laravel_linker  # noqa: F401
import hypergumbo_core.linkers.vue_template_method as _vue_template_method_linker  # noqa: F401
import hypergumbo_core.linkers.build_target as _build_target_linker  # noqa: F401
import hypergumbo_core.linkers.decorator_dispatch as _decorator_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.method_call_recovery as _method_call_recovery_linker  # noqa: F401
import hypergumbo_core.linkers.middleware_chain as _middleware_chain_linker  # noqa: F401
import hypergumbo_core.linkers.controller_routes as _controller_routes_linker  # noqa: F401
import hypergumbo_core.linkers.router_routes as _router_routes_linker  # noqa: F401
import hypergumbo_core.linkers.react_component as _react_component_linker  # noqa: F401
import hypergumbo_core.linkers.tauri_ipc as _tauri_ipc_linker  # noqa: F401
import hypergumbo_core.linkers.solidity_abi as _solidity_abi_linker  # noqa: F401
import hypergumbo_core.linkers.wasm_bindgen as _wasm_bindgen_linker  # noqa: F401
import hypergumbo_core.linkers.webidl_binding as _webidl_binding_linker  # noqa: F401
import hypergumbo_core.linkers.xpidl_interface as _xpidl_interface_linker  # noqa: F401
import hypergumbo_core.linkers.yjs_crdt as _yjs_crdt_linker  # noqa: F401
import hypergumbo_core.linkers.annotation_convention as _annotation_convention_linker  # noqa: F401
import hypergumbo_core.linkers.crypto_flow as _crypto_flow_linker  # noqa: F401
import hypergumbo_core.linkers.message_dispatch as _message_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.airflow_framework_dispatch as _airflow_framework_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.jackson_dispatch as _jackson_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.kafka_streams_dispatch as _kafka_streams_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.django_orm_dispatch as _django_orm_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers._third_party_bases as _third_party_bases_linker  # noqa: F401
import hypergumbo_core.linkers.rust_trait_dispatch as _rust_trait_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.receiver_type_dispatch as _receiver_type_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.single_holder_name as _single_holder_name_linker  # noqa: F401
import hypergumbo_core.linkers.site_resolution as _site_resolution_linker  # noqa: F401
from .entrypoints import (
    PROGRAM_START_KINDS, apply_rank_floor_and_cap, builds_go_module_binary,
    detect_entrypoint_candidates, detect_entrypoints, go_build_ignored,
    path_rank_penalties, request_ingress_entries,
)
from .routes import is_route, method_token, protocol_method_token, route_of
# INV-nosoz: one registry-backed answer to "is this an inheritance edge?"
from .edge_types import is_inheritance_edge_record
from .import_scope import ImportScope
from .ir import (
    AnalysisRun, PASS_VERSION,
    Symbol, Edge, ExternalRef, apply_external_id_remap, compute_config_fingerprint,
    create_boundary_nodes,
    deduplicate_edges,
    is_external_boundary,
)
from .metrics import compute_metrics
from .record_dicts import select_dicts
from .noise_filter import is_noise_symbol
from .profile import detect_profile
from .schema import (
    new_behavior_map,
    DEAD_CODE_MAYBE_SCHEMA_VERSION,
    READ_VIEW_SCHEMA_VERSION,
    REPEAT_FINDER_SCHEMA_VERSION,
    identity_digest,
)
from .sketch import generate_sketch, ConfigExtractionMode, SketchStats, display_representativeness_table
from .slice import (
    SliceQuery, slice_graph, AmbiguousEntryError, prefer_definitions, raise_if_ambiguous,
    qualified_name_ends_with, rank_slice_nodes,
)
from .selection.filters import is_excluded_kind
from .limits import Limits
from .tier_filter import apply_tier_filter
from .tool_path import neutral_directory
from .supply_chain import (
    own_package_name,
    DERIVED_PATH_PATTERNS,
    FileClassification,
    classify_file,
    collect_first_party_package_names,
    collect_in_tree_packages,
    declaration_ecosystem,
    detect_package_roots,
    format_vendored_disclosure,
    vendored_analysed_summary,
)
from .ranking import (
    STATIC_TEST_REACH_BLIND_SPOT,
    rank_symbols,
    compute_symbol_mention_centrality_batch, compute_raw_in_degree,
)
from .paths import is_test_node as _is_test_node
from .dead_code_structure import (
    call_family as _call_family,
    candidate_roots,
    confidence_order,
    name_mentions,
)
from .compact import (
    CompactConfig,
    format_compact_behavior_map,
    format_tiered_behavior_map,
    generate_tier_filename,
    parse_tier_spec,
    DEFAULT_TIERS,
)
from .build_grammars import build_all_grammars, check_grammar_availability
from .gitleaks import (
    is_gitleaks_available,
    install_gitleaks,
    uninstall_gitleaks,
    scan_content_cached,
    format_secret_warning,
    get_install_nag,
)
from .backend_selection import (
    RUST_ANALYZER_ENV_VAR,
    resolve_rust_analyzer_optin,
)
from .catalogue_inventory import build_inventory
from .repo_tier_offer import maybe_offer_repo_tier_examples
from .catalogue_home import (
    materialize_catalogue_home,
    user_catalogue_home,
    user_channel_files,
    user_overlay_paths,
)
from .user_config import LayeredConfig
from .rust_analyzer_install import (
    is_rust_analyzer_available,
    uninstall_rust_analyzer,
)
from .framework_patterns import (
    enrich_symbols,
    get_frameworks_dir,
    resolve_deferred_symbol_refs,
    strip_test_file_only_concepts,
)
from .partial_install_warnings import check_partial_install_warnings

# cli.py imports .cfg / .io_boundary / .taint only INSIDE function bodies —
# deliberate, for startup cost and cycle avoidance — so their types are
# TYPE_CHECKING-only and the runtime import graph is unchanged.
if TYPE_CHECKING:  # pragma: no cover - typing only
    from .cfg import DdgEdge, DefinitionExposure
    from .dataflow_scope import LanguageDataflowScope, SanitizerScope
    from .ddg_build import ReturnStatement
    from .discovery import TraceDeps
    from .io_boundary import IoChain
    from .scip.sites import SiteTable
    from .taint import TaintSanitizer, TaintSink, TaintSource

# One row of the explain edge table: (in_degree, name, path, line, id,
# node, edge_type, edge_dict). Written out at three sites otherwise.
_ExplainEdgeRow = tuple[
    int, str, str, int, str, Optional[Dict[str, Any]], str, Dict[str, Any],
]


# ADR-0042: glob patterns for the survey map + its budget-tier side-outputs in a
# cache dir, canonical (``survey.json`` / ``survey.<tier>.json``) and legacy
# (``hypergumbo.results*.json``), used for artifact reporting and the
# pre-existing-vs-freshly-generated diff in cmd_sketch.
_SURVEY_ARTIFACT_GLOBS = ("survey*.json", "hypergumbo.results*.json")


def _glob_survey_artifacts(cache_dir: Path) -> set[Path]:
    """Return the survey map + tier artifacts in ``cache_dir`` (canonical and
    legacy names). Non-recursive: excludes per-route slice files under
    ``survey.slices/`` and sketch ``.md`` side-outputs."""
    return {p for pat in _SURVEY_ARTIFACT_GLOBS for p in cache_dir.glob(pat)}


def _setup_locale_filtering(
    repo_root: Path,
    locale: str | None,
) -> None:
    """Detect locale documentation directories and configure filtering.

    Scans the repo for translated doc directories (GitLab-style doc-locale/<lang>/
    or FastAPI-style docs/<lang>/). Logs what was found and what decision was made
    to stderr. Sets the global locale excludes so find_files() skips the
    appropriate directories.

    Args:
        repo_root: Repository root path.
        locale: The --locale flag value. None means "use default (exclude
            translations)", a string like "ja-jp" means "swap to that locale".
    """
    from .discovery import detect_locale_dirs, set_locale_excludes

    info = detect_locale_dirs(repo_root)
    if info is None:
        if locale is not None:
            print(
                f"WARNING: --locale {locale} specified but no translated "
                f"documentation directories found in {repo_root}",
                file=sys.stderr,
            )
        return

    # Log what we found
    lang_list = ", ".join(info.languages)
    print(
        f"Locale docs detected ({info.style}): "
        f"{len(info.languages)} language(s) [{lang_list}]",
        file=sys.stderr,
    )

    try:
        excludes = info.excludes_for_locale(locale)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    set_locale_excludes(excludes)

    # Log the decision
    if locale is None:
        excluded_str = ", ".join(d.name for d in excludes)
        print(
            f"  Excluding translated docs: {excluded_str} "
            f"(use --locale <code> to analyze a specific translation)",
            file=sys.stderr,
        )
    else:
        print(
            f"  Using locale '{locale}' instead of primary docs",
            file=sys.stderr,
        )


# =============================================================================
# Custom Help Formatter for Grouped Subcommands
# =============================================================================


class GroupedSubcommandHelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Help formatter that groups subcommands with visual separators.

    Subcommands can be assigned to groups by setting a 'group' attribute on the
    subparser's _ChoicesPseudoAction. Groups are displayed in order by their
    'group_order' attribute, with a visual separator between groups.

    Example:
        sub = parser.add_subparsers()
        p = sub.add_parser('sketch', help='...')
        _set_subparser_group(sub, 'sketch', 'core', 0)
    """

    def _format_action(self, action: argparse.Action) -> str:
        """Format an action, with special handling for subparsers."""
        # Only customize subparser actions
        if not isinstance(action, argparse._SubParsersAction):
            return super()._format_action(action)

        # Get all subactions (the individual subcommands)
        subactions = list(action._get_subactions())

        # Group subactions by their 'group' attribute
        groups: Dict[str, Dict[str, Any]] = {}
        for subaction in subactions:
            group_name = getattr(subaction, "group", "default")
            group_order = getattr(subaction, "group_order", 999)
            suborder = getattr(subaction, "suborder", 0)
            if group_name not in groups:
                groups[group_name] = {"order": group_order, "actions": []}
            groups[group_name]["actions"].append((suborder, subaction))

        # Sort actions within each group by suborder
        for info in groups.values():
            info["actions"].sort(key=lambda x: x[0])
            info["actions"] = [action for _, action in info["actions"]]

        # Sort groups by (order, name)
        sorted_groups = sorted(groups.items(), key=lambda x: (x[1]["order"], x[0]))

        # Build the formatted output
        parts = []

        # Calculate max width for alignment
        max_length = 0
        for _, info in sorted_groups:
            for subaction in info["actions"]:
                invocation = self._format_action_invocation(subaction)
                max_length = max(max_length, len(invocation))

        # Add some padding
        action_width = max_length + 2

        for idx, (_, info) in enumerate(sorted_groups):
            # Add separator between groups (not before first group)
            if idx > 0:
                separator = " " * self._current_indent
                separator += "-" * action_width
                separator += "  "
                separator += "-" * 26
                parts.append(separator + "\n")

            # Format each subaction in this group
            for subaction in info["actions"]:
                parts.append(self._format_subaction(subaction, action_width))

        return "".join(parts)

    def _format_subaction(self, action: argparse.Action, action_width: int) -> str:
        """Format a single subcommand action."""
        # Get the command name
        invocation = self._format_action_invocation(action)

        # Get help text
        help_text = action.help or ""

        # Build the line with proper indentation and alignment
        indent = " " * self._current_indent
        # Pad invocation to action_width for alignment
        padded_invocation = invocation.ljust(action_width)

        return f"{indent}{padded_invocation}{help_text}\n"


#: The heading ``--help --all`` prints over each group of subcommands. A
#: subcommand's group must be one of these keys (test_cli_docs_prose_gate).
HELP_GROUP_LABELS = {
    "core": "CORE ANALYSIS COMMANDS",
    "extras": "INSTALLATION & MAINTENANCE COMMANDS",
    "trust": "TRUST, CACHE & CATALOGUE COMMANDS",
}


def _set_subparser_group(
    subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]",
    name: str,
    group: str,
    group_order: int,
    suborder: int = 0,
) -> None:
    """Set the group for a subparser by name.

    Args:
        subparsers: The _SubParsersAction from add_subparsers()
        name: The name of the subparser (e.g., 'sketch')
        group: The group name (e.g., 'core', 'extras')
        group_order: Sort order for the group (lower = earlier)
        suborder: Sort order within the group (lower = earlier, default 0)
    """
    # Find the _ChoicesPseudoAction for this subparser
    for choice_action in subparsers._choices_actions:
        if choice_action.dest == name:
            # argparse's _ChoicesPseudoAction has no group/group_order/suborder
            # attributes; we stash them here and read them back in
            # _get_subparsers_by_group. The typeshed Action stub does not model
            # these dynamic attributes, so the attr-defined is a stub gap.
            choice_action.group = group  # type: ignore[attr-defined]
            choice_action.group_order = group_order  # type: ignore[attr-defined]
            choice_action.suborder = suborder  # type: ignore[attr-defined]
            return
    # If we get here, the subparser wasn't found (shouldn't happen)
    raise ValueError(f"Subparser '{name}' not found")  # pragma: no cover


def _get_subparsers_by_group(
    subparsers_action: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> List[tuple[str, argparse.ArgumentParser, str, bool]]:
    """Get subparser names ordered by group.

    Returns:
        List of (name, subparser, group, is_new_group) tuples ordered by
        (group_order, suborder) within each group.
    """
    # Build list with group info
    items = []
    for choice_action in subparsers_action._choices_actions:
        name = choice_action.dest
        group = getattr(choice_action, "group", "default")
        order = getattr(choice_action, "group_order", 999)
        suborder = getattr(choice_action, "suborder", 0)
        subparser = subparsers_action.choices.get(name)
        if subparser:
            items.append((order, group, suborder, name, subparser))

    # Sort by (group_order, group, suborder)
    items.sort(key=lambda x: (x[0], x[1], x[2]))

    # Return just (name, subparser) pairs with group info for separators
    result = []
    prev_group = None
    for _order, group, _suborder, name, subparser in items:
        result.append((name, subparser, group, group != prev_group))
        prev_group = group

    return result


#: A run whose graph has fewer symbols and edges than this forces no garbage
#: collection. See :func:`_collect_if_large`.
_FORCED_GC_MIN_GRAPH = 500_000


def _collect_if_large(graph_size: int) -> None:
    """Force a full garbage collection, on a large graph only.

    ``run_survey`` asks for a collection after writing each budget tier and
    once before the final write, to hand memory back early on very large
    repositories. A full collection walks every tracked object in the
    PROCESS, so what it costs depends on the process and not on the run: a
    second or more on a large repository, and a large share of a test
    worker's time.

    It frees next to nothing: the symbol and edge lists are released by
    reference counting the moment they are deleted, so a collection finds
    only stray cycles. So below ``_FORCED_GC_MIN_GRAPH`` symbols and edges
    nothing is forced. The threshold sits above every graph size on which a
    forced collection has been seen to free nothing; a larger run still
    collects, since nothing shows that it gains nothing.
    """
    if graph_size >= _FORCED_GC_MIN_GRAPH:
        gc.collect()


def _log_memory(label: str) -> None:  # pragma: no cover
    """Log current memory usage if HG_MEMORY_DEBUG is set.

    Uses resource.getrusage to get max RSS (resident set size).
    Output format: "MEMORY: <label>: <MB> MB"

    Only logs if HG_MEMORY_DEBUG environment variable is set.
    """
    if not os.environ.get("HG_MEMORY_DEBUG"):
        return
    # ru_maxrss is in KB on Linux, bytes on macOS
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Normalize to MB (Linux uses KB, macOS uses bytes)
    rss_mb = rss_kb / 1024 if sys.platform != "darwin" else rss_kb / (1024 * 1024)
    print(f"MEMORY: {label}: {rss_mb:.1f} MB", file=sys.stderr)


def _find_git_root(start_path: Path) -> Optional[Path]:
    """Find the git repository root by walking up from start_path.

    Args:
        start_path: Directory to start searching from.

    Returns:
        Path to git root (directory containing .git), or None if not in a git repo.
    """
    current = start_path.resolve()
    while current != current.parent:
        if (current / ".git").exists():
            return current
        current = current.parent
    # Check root directory too (only possible at filesystem root like /)
    if (current / ".git").exists():  # pragma: no cover
        return current  # pragma: no cover
    return None


def _discover_input_file(repo_root: Path) -> Optional[Path]:
    """Auto-discover a survey artifact from cache or repo root.

    Search order:
    1. Cache directory: ~/.cache/hypergumbo/<fingerprint>/results/<state>[-<backends>]/<analyzer_identity>/
       (the state segment carries the set of backends that will run, on and installed,
       when it is non-empty — WI-givib — so a read command finds a two-arm artifact only
       under the same resolved set)
    2. Repo root: <repo>/

    This enables the seamless workflow where 'hypergumbo survey .' (which caches
    results) is automatically discovered by search/explain/routes/slice/symbols
    commands. Both locations are searched via the merged ``find_survey_in_dir``
    resolver (ADR-0042 §4), so the canonical ``survey.json`` and every legacy
    alias (``hypergumbo.results.json`` / ``hg.json`` / ``bm.json`` /
    ``behavior_map.json``), plain or ``.gz``, are all discovered.

    Args:
        repo_root: Repository root path.

    Returns:
        Path to a survey artifact if found, None otherwise.
    """
    # First, check cache directory (where 'hypergumbo survey' saves by
    # default). Read commands take no ``--exclude``, so this is the plain
    # key: a survey run with ``-e`` lives under its own key and is never
    # what a read command finds (WI-tisuj).
    try:
        from .sketch_embeddings import _get_results_cache_dir

        # Looking leaves nothing behind: an empty entry is not made (WI-dojot).
        cached = find_survey_in_dir(_get_results_cache_dir(repo_root, create=False))
        if cached is not None:
            return cached
    except Exception:  # pragma: no cover - cache discovery errors
        pass

    # Fall back to repo root (for explicit --out or legacy workflows)
    return find_survey_in_dir(repo_root)


_CommandFn = TypeVar("_CommandFn", bound=Callable[..., Any])


def _restores_declaration(fn: _CommandFn) -> _CommandFn:
    """Restore the declared test inputs ``fn`` found, on every exit path.

    ADR-0004 point 10. A command that reads a saved map puts the map's
    declared test-input directories into effect for the rest of the command
    (:func:`_load_command_substrate`); this decorator is what takes them out
    again, whoever called the command -- ``main``, a test, a library. Every
    function that calls ``_load_command_substrate`` carries it
    (``test_declared_test_inputs.py`` checks the pairing on this module's
    source).
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from .declared_test_inputs import active_declaration, install_declaration

        previous = active_declaration()
        try:
            return fn(*args, **kwargs)
        finally:
            install_declaration(previous)

    return cast(_CommandFn, wrapper)


def _write_out_file(path: Path, text: str) -> None:
    """Write ``text`` at a path the user named with ``--out``, creating its
    folder when it is not there.

    Every command that writes a user-named file creates the folder first:
    the flag means "put it there", and a missing folder is not the user's
    mistake to be told about (it used to be an "internal error", exit 70, on
    the commands that skipped the step). A command with one text to write
    goes through here; ``test_cli_out_creates_its_folder`` checks that every
    function calling a ``user_out`` writer creates the folder.
    """
    user_out_mkdir(path.parent, parents=True, exist_ok=True)
    user_out_write(path, text)


def _load_command_substrate(path: "Path | str") -> Dict[str, Any]:
    """``load_substrate`` for a CLI command, with the map's declared test
    inputs put into effect for the rest of that command. Call it only from a
    function decorated with :func:`_restores_declaration`; anything else uses
    ``survey_io.reading_substrate``."""
    from .declared_test_inputs import declaration_from_map, install_declaration

    behavior_map = load_substrate(path)
    install_declaration(declaration_from_map(behavior_map))
    return behavior_map


def _get_or_run_analysis(
    repo_root: Path,
    explicit_input: Optional[str] = None,
    show_progress: bool = True,
    minimal: bool = False,
) -> tuple[Path, bool, list[Path]]:
    """Get cached behavior map or run analysis if needed.

    Provides seamless auto-analysis: commands that need a behavior map will
    automatically run 'hypergumbo survey' if no cached results exist.

    Args:
        repo_root: Repository root path.
        explicit_input: Explicit --input path (takes precedence).
        show_progress: Whether to show progress during analysis.
        minimal: When True and an analysis actually has to run, decline the
            side outputs the calling command does not read (budget-tier
            previews, per-handler slices, sketch pre-computation). Opt-in per
            WI-bikod; see _add_minimal_argument for the rationale and limits.
            Irrelevant on a cache hit, where no analysis runs at all.

    Returns:
        Tuple of (input_path, was_cached, generated_artifacts):
        - input_path: Path to behavior map file
        - was_cached: True if using cached results, False if freshly generated
        - generated_artifacts: List of generated file paths (empty if cached)
    """
    # If explicit --input provided, use it directly. A path that does not
    # exist, or cannot be read, is refused by the caller's load_substrate as
    # SubstrateError, which main() maps to exit 2. Do not check it here and
    # let each caller pick its own exit code: 1 is the code verify-claims
    # gives a violated claim (history: WI-nidun).
    if explicit_input:
        return Path(explicit_input), True, []  # Treat explicit input as "cached"

    # Try to discover cached results
    cached_path = _discover_input_file(repo_root)
    if cached_path is not None:
        return cached_path, True, []

    # A positional path that is not a directory (with no --input and no cached
    # results) is not a repository to analyze — running analysis on a
    # non-directory would silently yield empty output and a "No X found" with
    # rc=0. Fail loudly with guidance instead. (A behavior-map file belongs on
    # --input; the SubstrateError is caught by main()'s dispatch → rc=2.)
    # (INV-jibof)
    if not repo_root.is_dir():
        raise SubstrateError(
            f"{repo_root}: not a directory. Pass a repository directory, or "
            f"pass a behavior map via --input."
        )

    # No cached results - run analysis
    print(
        "[hypergumbo] No cached results found, running analysis...",
        file=sys.stderr,
    )

    # The implicit path is the ONE place ten commands share, so the --minimal
    # opt-out is applied here rather than at ten call sites (WI-bikod). Passing the flags
    # only when `minimal` keeps the default kwargs absent, which is what
    # test_without_minimal_the_defaults_are_untouched pins.
    side_output_opts: dict[str, Any] = {}
    if minimal:
        side_output_opts = {
            "no_sketch_fan_out": True,
            "enable_handler_slices": False,
            "include_sketch_precomputed": False,
        }
    generated_files = run_survey(
        repo_root=repo_root,
        out_path=None,  # Use default cache location
        progress=show_progress,
        **side_output_opts,
    )

    # Use the map path run_survey ACTUALLY wrote (out_path is appended to
    # generated_files at the write site) rather than re-deriving it via
    # _discover_input_file. That helper recomputes the ``<state_hash>``
    # cache-dir segment from live git-dirty content (compute_repo_fingerprint);
    # if the repo's dirty content changes during the multi-second analysis
    # (e.g. concurrent writes to tracked files), the recomputed segment drifts
    # from the write-time value and the freshly written map is not found.
    # Select the main map BY NAME so a budget side-output (survey.<tier>.json)
    # or a handler-slice file is never returned in its place. (INV-somup)
    new_path = next(
        (p for p in generated_files if p.name == CANONICAL_SURVEY_FILENAME),
        None,
    )
    if new_path is None:  # pragma: no cover - run_survey always appends the main map
        # A bug, not bad input: main() reports it as an internal error (70).
        raise RuntimeError(
            f"the analysis wrote no {CANONICAL_SURVEY_FILENAME} for {repo_root}"
        )

    return new_path, False, generated_files


def _print_output_summary(
    command: str,
    artifacts: list[Path] | None = None,
    stdout_output: bool = False,
    file: Any = None,
    embeddings_dir: Path | None = None,
    cached_artifacts: set[Path] | None = None,
) -> None:
    """Print consistent output summary at end of command execution.

    Always prints as the last thing, even if no artifacts generated.

    Args:
        command: The hypergumbo subcommand name (e.g., "sketch", "survey")
        artifacts: List of generated file paths (None or empty for stdout-only)
        stdout_output: If True, indicate output went to stdout
        file: Output file (default: sys.stdout). Use sys.stderr for JSON output
            modes to avoid breaking JSON parsing.
        embeddings_dir: If provided, show where embeddings are cached.
        cached_artifacts: Set of artifact paths that were pre-existing (not freshly
            generated). These will be marked with "[cached]" in the output.
    """
    if file is None:
        file = sys.stdout

    cached_set = cached_artifacts or set()
    generated_count = 0
    cached_count = 0

    seen: set[Path] = set()
    deduped: list[Path] = []
    if artifacts:
        for artifact_path in artifacts:
            resolved = artifact_path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            deduped.append(artifact_path)
            if artifact_path in cached_set:
                cached_count += 1
            else:
                generated_count += 1

    # Build summary line
    parts = []
    if generated_count > 0:
        parts.append(f"Generated {generated_count} artifact(s)")
    if cached_count > 0:
        parts.append(f"Using {cached_count} cached")
    if not parts:
        parts.append("Generated 0 artifact(s)")

    print(f"\n[hypergumbo {command}] {', '.join(parts)}", file=file)

    for artifact_path in deduped:
        prefix = "[cached] " if artifact_path in cached_set else ""
        print(f"  {prefix}{artifact_path.resolve()}", file=file)
    if stdout_output:
        print("  Output: stdout", file=file)
    if embeddings_dir:  # pragma: no cover - only when embeddings available
        print(f"  Embeddings cached: {embeddings_dir.resolve()}", file=file)


def _generate_sketch_filename(
    tokens: int | None = None,
    exclude_tests: bool = False,
    with_source: bool = False,
) -> str:
    """Generate a descriptive filename for cached sketch.

    The filename encodes the token budget and non-default flags so users
    can easily find the right cached sketch.

    Examples:
        - sketch.md (no budget)
        - sketch.8000.md (8000 token budget)
        - sketch.16000.md (16000 token budget)
        - sketch.8000.notests.md (8000 tokens, exclude_tests=True)
        - sketch.8000.withsource.md (8000 tokens, with_source=True)
        - sketch.8000.notests.withsource.md (both flags)

    Args:
        tokens: Token budget (None for no budget).
        exclude_tests: Whether test files were excluded.
        with_source: Whether source content was included.

    Returns:
        Filename like "sketch.4000.notests.md"
    """
    parts = ["sketch"]

    if tokens is not None:
        parts.append(str(tokens))

    if exclude_tests:
        parts.append("notests")

    if with_source:
        parts.append("withsource")

    return ".".join(parts) + ".md"


def _get_or_generate_comparison_sketch(
    repo_root: Path,
    cache_dir: "Path | None",
    budget: int,
    *,
    exclude_tests: bool,
    with_source: bool,
    gen_kwargs: Mapping[str, Any],
) -> SketchStats:
    """Return the representativeness :class:`SketchStats` for a comparison-budget
    sketch, reusing the on-disk cache when present (WI-ribag).

    The 4x/16x comparison sketches feed the representativeness table and are
    ``cache_write``-ten to the per-(repo, state, analyzer-identity) cache dir;
    generating them is the dominant cost of a warm ``sketch``, so they are read
    back rather than regenerated (INV-papuj). When both the cached sketch text and its
    serialized stats sidecar are present for the current state, they are read
    back and the expensive ``generate_sketch`` call is skipped; otherwise the
    sketch is generated and BOTH artifacts are cached so the next warm run hits.
    A present file in the state-scoped cache dir is fresh by construction (any
    source change rotates the dir), so existence is the only freshness check
    needed. ``exclude_tests`` / ``with_source`` are explicit (not in
    ``gen_kwargs``) because they also key the cache filename.
    """
    sketch_filename = _generate_sketch_filename(
        tokens=budget, exclude_tests=exclude_tests, with_source=with_source,
    )
    sketch_path = cache_dir / sketch_filename if cache_dir is not None else None
    stats_path = (
        cache_dir / Path(sketch_filename).with_suffix(".stats.json")
        if cache_dir is not None else None
    )
    if (
        sketch_path is not None and sketch_path.exists()
        and stats_path is not None and stats_path.exists()
    ):
        try:
            return SketchStats.from_dict(json.loads(stats_path.read_text()))
        except (OSError, ValueError):  # pragma: no cover - corrupt cache regenerates
            pass

    stats = SketchStats()
    sketch_text = generate_sketch(
        repo_root,
        max_tokens=budget,
        exclude_tests=exclude_tests,
        with_source=with_source,
        stats_out=stats,
        **gen_kwargs,
    )
    if sketch_path is not None and stats_path is not None:
        cache_write(sketch_path, sketch_text)
        cache_write(stats_path, json.dumps(stats.to_dict()))
    return stats


def _reject_unknown_choice(
    value: str,
    valid: "frozenset[str]",
    *,
    subcommand: str,
    noun: str,
    list_valid: bool = False,
) -> int | None:
    """Reject a CLI filter value not in an enumerable set (INV-fabov family).

    Returns ``None`` when ``value`` is a member of ``valid``; otherwise prints
    a clear error plus a difflib did-you-mean suggestion to stderr and returns
    exit code 2. It is the shared guard against silently accepting an
    invalid filter value, and mirrors the inline ``config <language>``
    validation (INV-gufod) so every "unknown <noun>" rejection reads
    identically. ``list_valid`` adds the whole set, for one short enough to
    read (the I/O boundary types); a set of hundreds gets the suggestion only.
    """
    if value in valid:
        return None
    import difflib
    close = difflib.get_close_matches(value, sorted(valid), n=3, cutoff=0.5)
    print(
        f"hypergumbo {subcommand}: error: '{value}' is not a known {noun}.",
        file=sys.stderr,
    )
    if close:
        print(f"  Did you mean: {', '.join(close)}?", file=sys.stderr)
    if list_valid:
        print(f"  Valid: {', '.join(sorted(valid))}", file=sys.stderr)
    return 2


def _validate_require_sections(require_sections: "list[str] | None") -> int | None:
    """Validate ``sketch --require-section`` names (WI-furop / INV-fabov).

    Each value must name a real sketch section; a typo (``Key Sympols``) or a
    wrong case (``key symbols``) otherwise silently buys no budget guarantee.
    Returns ``None`` when every name is valid (or the list is empty/None);
    otherwise returns exit code 2 after printing the first offender's error.
    """
    from .sketch import VALID_SKETCH_SECTIONS

    for section in require_sections or []:
        rc = _reject_unknown_choice(
            section, VALID_SKETCH_SECTIONS, subcommand="sketch", noun="section"
        )
        if rc is not None:
            return rc
    return None


def _in_shared_map_reads(fn: _CommandFn) -> _CommandFn:
    """Run ``fn`` inside :func:`sketch.shared_map_reads`.

    A decorator, not a ``with`` block around a helper, so the command's body
    stays in the ``cmd_*`` function the source scans read: the consent check
    (``test_backend_consent_cli``) and the declaration pairing
    (``test_declared_test_inputs``).
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from .sketch import shared_map_reads

        with shared_map_reads():
            return fn(*args, **kwargs)

    return cast(_CommandFn, wrapper)


@_in_shared_map_reads
@_restores_declaration
def cmd_sketch(args: argparse.Namespace) -> int:
    """Generate token-budgeted Markdown sketch to stdout.

    The sketch and its 4x and 16x comparison sketches are built from one
    survey, so they share its read and the budget-independent work done on it
    (:func:`sketch.shared_map_reads`, applied by :func:`_in_shared_map_reads`).
    """
    repo_root = Path(args.path).resolve()

    if not repo_root.exists():
        print(f"Error: path does not exist: {repo_root}", file=sys.stderr)
        return 1

    # A single-file argument crashes downstream in
    # _format_structure_tree_fallback (Path.iterdir() raises
    # NotADirectoryError). Reject early with a hint pointing at the
    # likely intent — analyse the parent directory. (WI-zujum)
    if not repo_root.is_dir():
        parent = repo_root.parent
        print(
            f"Error: {repo_root} is a file, not a directory.\n"
            f"hypergumbo analyses repositories. Try its parent directory:\n"
            f"  hypergumbo {parent}",
            file=sys.stderr,
        )
        return 1

    # Reject unknown --require-section names before any analysis, so a typo /
    # wrong case errors loudly instead of silently buying no budget guarantee
    # (WI-furop, INV-fabov).
    rc = _validate_require_sections(getattr(args, "require_sections", []))
    if rc is not None:
        return rc

    # Warn if analyzing a subdirectory of a git repo
    git_root = _find_git_root(repo_root)
    if git_root is not None and git_root.resolve() != repo_root.resolve():
        # Reconstruct command with original flags but new path
        cmd_parts = ["hypergumbo", "sketch"]
        if args.tokens:
            cmd_parts.extend(["-t", str(args.tokens)])
        if getattr(args, "exclude_tests", False):
            cmd_parts.append("-x")
        cmd_parts.append(str(git_root))
        suggested_cmd = " ".join(cmd_parts)
        print(
            f"NOTE: Your repo root appears to be at {git_root}\n"
            f"      You may want to run: {suggested_cmd}\n",
            file=sys.stderr,
        )

    # Default to 8000 tokens when -t not specified (unified behavior)
    max_tokens = args.tokens if args.tokens else DEFAULT_SKETCH_TOKENS
    exclude_tests = getattr(args, "exclude_tests", False)
    first_party_priority = getattr(args, "first_party_priority", True)
    extra_excludes = getattr(args, "extra_excludes", [])
    locale = getattr(args, "locale", None)
    verbose = getattr(args, "verbose", False)

    # Detect and filter locale documentation directories
    _setup_locale_filtering(repo_root, locale)

    # Convert string mode to enum
    mode_str = getattr(args, "config_extraction_mode", "hybrid")
    config_mode = {
        "heuristic": ConfigExtractionMode.HEURISTIC,
        "embedding": ConfigExtractionMode.EMBEDDING,
        "hybrid": ConfigExtractionMode.HYBRID,
    }.get(mode_str, ConfigExtractionMode.HYBRID)

    # Get embedding-related parameters
    max_config_files = getattr(args, "max_config_files", 15)
    fleximax_lines = getattr(args, "fleximax_lines", 100)
    max_chunk_chars = getattr(args, "max_chunk_chars", 800)
    language_proportional = getattr(args, "language_proportional", False)
    show_progress = getattr(args, "progress", False)
    readme_debug = getattr(args, "readme_debug", False)
    with_source = getattr(args, "with_source", False)

    # Load cached results if --input is provided
    cached_results = None
    input_path = getattr(args, "input", None)
    if input_path:
        # A missing or unreadable path raises SubstrateError (exit 2).
        input_file = Path(input_path)
        cached_results = _load_command_substrate(input_file)

        # Warn if results file is older than any source files in repo.
        # NOTE: this freshness check intentionally walks the working tree
        # (not the map's node paths): its purpose is to detect source files
        # that changed OR were ADDED since the map was generated — a new file
        # is precisely a staleness signal and by definition is not yet in the
        # map. So the rest of the --input path reads files through the
        # synthetic FileIndex generate_sketch builds from the map's node
        # paths, but this check deliberately does not (history: INV-jumim).
        results_mtime = input_file.stat().st_mtime
        newest_source_mtime = 0.0
        for ext in ["*.py", "*.js", "*.ts", "*.tsx", "*.go", "*.rs", "*.java"]:
            for src_file in repo_root.rglob(ext):
                try:
                    src_mtime = src_file.stat().st_mtime
                    if src_mtime > newest_source_mtime:
                        newest_source_mtime = src_mtime
                except OSError:  # pragma: no cover
                    continue
        if newest_source_mtime > results_mtime:
            print(
                f"NOTE: {input_path} may be stale (source files modified since).\n"
                f"      Run 'hypergumbo survey' to regenerate.\n",
                file=sys.stderr,
            )

    # If --readme-debug, show README extraction debug info before sketch
    if readme_debug:
        from .sketch import _find_readme_path
        from .sketch_embeddings import (
            ReadmeExtractionDebug,
            extract_readme_description_embedding,
        )

        readme_path = _find_readme_path(repo_root)
        if readme_path:
            result = extract_readme_description_embedding(readme_path, debug=True)
            if result:
                # debug=True always yields a ReadmeExtractionDebug (never the
                # str form); the union return type can't express that the
                # concrete type depends on the debug flag.
                assert isinstance(result, ReadmeExtractionDebug)
                print("README Extraction Debug:", file=sys.stderr)
                print(f"  Description: {result.description!r}", file=sys.stderr)
                print(f"  k-scores: {result.k_scores}", file=sys.stderr)
                print(f"  Final k: {result.final_k}", file=sys.stderr)
                print(f"  Stopped early: {result.stopped_early}", file=sys.stderr)
                if result.quality_drop is not None:
                    print(f"  Quality drop: {result.quality_drop:.1%}", file=sys.stderr)  # pragma: no cover - only set on early stop
                print(f"  Lines processed: {result.lines_processed}", file=sys.stderr)
                print(f"  Elapsed: {result.elapsed_seconds:.2f}s", file=sys.stderr)
                print(file=sys.stderr)
        else:
            print("README Extraction Debug: No README found", file=sys.stderr)

    # Get cache directory for artifact discovery (under the key this run's
    # excludes select, WI-tisuj)
    from .sketch_embeddings import _get_results_cache_dir
    try:
        cache_dir = _get_results_cache_dir(repo_root, extra_excludes=extra_excludes)
    except Exception:  # pragma: no cover - cache discovery errors
        cache_dir = None

    # Snapshot existing results files BEFORE generating sketch
    # Any results files that existed before are "cached" (reused, not freshly generated)
    pre_existing_results: set[Path] = set()
    if cache_dir is not None:
        try:
            pre_existing_results = _glob_survey_artifacts(cache_dir)
        except Exception:  # pragma: no cover - cache discovery errors
            pass

    # Track stats for representativeness table (always enabled with default budget)
    stats = SketchStats()

    sketch = generate_sketch(
        repo_root,
        max_tokens=max_tokens,
        exclude_tests=exclude_tests,
        first_party_priority=first_party_priority,
        extra_excludes=extra_excludes,
        config_extraction_mode=config_mode,
        verbose=verbose,
        max_config_files=max_config_files,
        fleximax_lines=fleximax_lines,
        max_chunk_chars=max_chunk_chars,
        language_proportional=language_proportional,
        progress=show_progress,
        cached_results=cached_results,
        with_source=with_source,
        stats_out=stats,
        require_sections=getattr(args, "require_sections", None) or None,
    )

    # Secret scanning (opt-out with --no-secret-scan).
    # scan_content_cached lets warm sketch runs reuse a prior gitleaks result
    # keyed on the sketch content hash (WI-julir). The per-state
    # cache_dir already lives under the per-repo-state directory, so any
    # source-file change rotates the directory and invalidates the cache.
    no_secret_scan = getattr(args, "no_secret_scan", False)
    if not no_secret_scan:
        if is_gitleaks_available(repo_root=repo_root):
            findings = scan_content_cached(sketch, cache_dir, repo_root=repo_root)
            if findings is None:
                # gitleaks is there but did not run, timed out, or wrote
                # nothing readable. Saying "complete" here would be the lie.
                print(
                    "\u26a0\ufe0f  Secret scan did not run (gitleaks failed or "
                    "timed out): this sketch was NOT checked for secrets.",
                    file=sys.stderr,
                )
            elif findings:
                print(format_secret_warning(findings), file=sys.stderr)
            else:
                # Always remind that this is best-effort
                print(
                    "\u2139\ufe0f  Secret scan complete (best-effort, not exhaustive).",
                    file=sys.stderr,
                )
        else:
            print(get_install_nag(), file=sys.stderr)

    print(sketch)

    # Remove the legacy /tmp/hypergumbo_sketch_compare/ directory, where
    # older releases left comparison sketches (uncleaned, with filenames
    # shared across repos). The path is unambiguously ours, so it is safe
    # to remove. (WI-jupar)
    import tempfile as _tempfile
    _legacy_compare_dir = (
        Path(_tempfile.gettempdir()) / "hypergumbo_sketch_compare"
    )
    # Routed through the wrapper so the write is attributed to the
    # tmp_artifact zone instead of surfacing as a raw host_fs flow
    # (INV-zudak). The wrapper has no ``ignore_errors`` option, so the
    # try/except below makes the removal fail-open: it is opportunistic
    # cleanup, and a stale directory owned by another user, a permission
    # error, or a path the zone guard refuses (a symlink out of the temp
    # dir: SafetyZoneViolation, not an OSError) must not abort ``sketch``.
    # The ``exists()`` is inside the guard too: before Python 3.12 it
    # raises on another user's protected symlink.
    try:
        if _legacy_compare_dir.exists():
            tmp_artifact_rmtree(_legacy_compare_dir)
    except (OSError, SafetyZoneViolation):
        pass

    # Generate 4x and 16x budget sketches for comparison table
    # Using 4x/16x (instead of 2x) reveals when large files start fitting.
    # --no-comparison-sketches opts out (batch/scripted single-budget runs
    # don't want the 3x generation cost or the representativeness table;
    # WI-fufop).
    no_comparison_sketches = getattr(args, "no_comparison_sketches", False)
    if max_tokens and stats is not None and not no_comparison_sketches:
        budget_4x = max_tokens * 4
        budget_16x = max_tokens * 16

        # Read each comparison sketch's stats from cache when fresh rather
        # than regenerating the (expensive) 4x/16x sketches — the dominant
        # warm-sketch cost (WI-ribag). The helper caches both
        # the sketch text and a stats sidecar; gen_kwargs are the
        # generate_sketch params that do NOT key the cache filename
        # (exclude_tests/with_source are passed separately because they do).
        comparison_kwargs = {
            "first_party_priority": first_party_priority,
            "extra_excludes": extra_excludes,
            "config_extraction_mode": config_mode,
            "verbose": False,
            "max_config_files": max_config_files,
            "fleximax_lines": fleximax_lines,
            "max_chunk_chars": max_chunk_chars,
            "language_proportional": language_proportional,
            "progress": False,
            "cached_results": cached_results,
        }
        stats_4x = _get_or_generate_comparison_sketch(
            repo_root, cache_dir, budget_4x,
            exclude_tests=exclude_tests, with_source=with_source,
            gen_kwargs=comparison_kwargs,
        )
        stats_16x = _get_or_generate_comparison_sketch(
            repo_root, cache_dir, budget_16x,
            exclude_tests=exclude_tests, with_source=with_source,
            gen_kwargs=comparison_kwargs,
        )

        display_representativeness_table(stats, stats_4x, stats_16x)

        # Comparison sketches live in cache_dir alongside the main
        # sketch (per-(repo, state, analyzer-identity)). The helper above wrote
        # them on a miss; on a hit they were already present. Point the user at
        # the cached paths either way.
        if cache_dir is not None:
            cache_4x = cache_dir / _generate_sketch_filename(
                tokens=budget_4x, exclude_tests=exclude_tests, with_source=with_source,
            )
            cache_16x = cache_dir / _generate_sketch_filename(
                tokens=budget_16x, exclude_tests=exclude_tests, with_source=with_source,
            )
            print(
                f"\nhypergumbo also cached comparison sketches:\n"
                f"  4x budget ({budget_4x:,}t):  {cache_4x}\n"
                f"  16x budget ({budget_16x:,}t): {cache_16x}\n",
                file=sys.stderr,
            )

    # Cache the sketch to a file with descriptive name
    sketch_cache_path: Path | None = None
    if cache_dir is not None:
        try:
            sketch_filename = _generate_sketch_filename(
                tokens=max_tokens,
                exclude_tests=exclude_tests,
                with_source=with_source,
            )
            sketch_cache_path = cache_dir / sketch_filename
            cache_write(sketch_cache_path, sketch)
        except Exception:  # pragma: no cover - cache write errors shouldn't break sketch
            sketch_cache_path = None

    # Gather artifacts that were generated
    artifacts: list[Path] = []
    embeddings_dir: Path | None = None

    if cache_dir is not None:
        try:
            # Find all survey map/tier files in cache (both new and existing)
            results_after = _glob_survey_artifacts(cache_dir)
            for f in sorted(results_after):
                artifacts.append(f)

            # Add cached sketch file to artifacts
            if sketch_cache_path is not None and sketch_cache_path.exists():
                artifacts.append(sketch_cache_path)

            # Check for embeddings directory
            # cache_dir is
            # `<fingerprint>/results/<state_hash>/<analyzer_identity>`,
            # so the walk back to `<fingerprint>` is three parents (WI-panih).
            fingerprint_dir = cache_dir.parent.parent.parent
            embed_dir = fingerprint_dir / "embeddings"
            if embed_dir.exists() and any(embed_dir.iterdir()):  # pragma: no cover
                embeddings_dir = embed_dir  # only when embeddings cached
        except Exception:  # pragma: no cover - cache inspection errors
            pass

    # Output summary (always to stdout at the end)
    # Mark results files that existed before sketch generation as cached
    _print_output_summary(
        "sketch",
        artifacts=artifacts if artifacts else None,
        stdout_output=True,
        embeddings_dir=embeddings_dir,
        cached_artifacts=pre_existing_results,
    )

    return 0


def cmd_run(args: argparse.Namespace) -> int:
    # ADR-0042 (WI-vatuf): ``hypergumbo run`` is a deprecated alias for
    # ``hypergumbo survey``. Warn once on stderr when invoked under the old
    # verb; ``command`` is absent when cmd_run is called directly (e.g. tests),
    # in which case the getattr guard reports None and no warning is emitted.
    if getattr(args, "command", None) == "run":
        print(
            "warning: 'hypergumbo run' is deprecated and will be removed in a "
            "future release; use 'hypergumbo survey' instead.",
            file=sys.stderr,
        )
    # The positional argument for `survey`/`run` is called `path` in the parser.
    repo_root = Path(args.path).resolve()

    # Same single-file guard as cmd_sketch — analysing a single file is not
    # a supported mode and crashes deeper in the pipeline (WI-zujum).
    if not repo_root.exists():
        print(f"Error: path does not exist: {repo_root}", file=sys.stderr)
        return 1
    if not repo_root.is_dir():
        parent = repo_root.parent
        print(
            f"Error: {repo_root} is a file, not a directory.\n"
            f"hypergumbo analyses repositories. Try its parent directory:\n"
            f"  hypergumbo survey {parent}",
            file=sys.stderr,
        )
        return 1

    out_path = Path(args.out) if args.out else None
    max_tier = getattr(args, "max_tier", None)
    max_files = getattr(args, "max_files", None)
    max_file_bytes = getattr(args, "max_file_bytes", None)
    compact = getattr(args, "compact", False)
    coverage = getattr(args, "coverage", 0.8)
    connectivity = getattr(args, "connectivity", True)
    budgets = getattr(args, "budgets", None)
    extra_excludes = getattr(args, "extra_excludes", [])
    frameworks = getattr(args, "frameworks", None)
    include_docs = getattr(args, "include_docs", False)
    show_progress = getattr(args, "progress", True)
    locale = getattr(args, "locale", None)
    enable_handler_slices = not getattr(args, "no_handler_slices", False)
    max_handler_slices = getattr(
        args, "max_handler_slices", _DEFAULT_MAX_HANDLER_SLICES
    )
    gzip_output = getattr(args, "gzip_output", False)

    if gzip_output and out_path is not None and not str(out_path).endswith(".gz"):
        out_path = Path(str(out_path) + ".gz")
        print(
            f"Note: --gzip active, writing to {out_path} "
            f"(appended .gz extension)",
            file=sys.stderr,
        )
    no_sketch_fan_out = getattr(args, "no_sketch_fan_out", False)
    reproducible = getattr(args, "reproducible", False)
    if reproducible:
        # Refuse a malformed SOURCE_DATE_EPOCH before any analysis runs.
        from .reproducible import reproducible_timestamp
        try:
            reproducible_timestamp()
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

    # Detect and filter locale documentation directories
    _setup_locale_filtering(repo_root, locale)

    generated_files = run_survey(
        repo_root=repo_root,
        out_path=out_path,
        max_tier=max_tier,
        max_files=max_files,
        max_file_bytes=max_file_bytes,
        compact=compact,
        coverage=coverage,
        connectivity=connectivity,
        budgets=budgets,
        extra_excludes=extra_excludes,
        frameworks=frameworks,
        include_docs=include_docs,
        progress=show_progress,
        enable_handler_slices=enable_handler_slices,
        max_handler_slices=max_handler_slices,
        gzip_output=gzip_output,
        no_sketch_fan_out=no_sketch_fan_out,
        reproducible=reproducible,
    )

    # Output summary (always at the end) — label with the actually-typed verb
    # (survey, or the deprecated run alias) so the summary matches invocation.
    _print_output_summary(
        getattr(args, "command", None) or "survey", artifacts=generated_files
    )

    # Surface the cache footprint after every run (INV-padum). The cache just
    # grew (a new state-hash entry was written), so this is when the user
    # is most likely to be in a position to act on the honk.
    #
    # Reclaim BEFORE reporting (WI-sidin). This is the moment the cache
    # grew, so it is the moment to bound it; running the honk first would
    # describe a size that no longer exists by the time the user reads it.
    # Eviction never touches the entry this run just wrote: it is named
    # here and kept whatever the times in the cache say (WI-dojot: neither
    # "the repository's newest" nor "inside the grace period" held for a
    # survey written into a folder that already existed).
    _housekeep_cache(
        _get_cache_base(), keep=_cache_entries_of(generated_files, _get_cache_base()))

    return 0



def _edge_from_dict(d: Dict[str, Any]) -> Edge:
    """Reconstruct an Edge from its dict representation."""
    return Edge.from_dict(d)


def _format_symbol_display_name(node: Dict[str, Any] | None, fallback_id: str = "") -> str:
    """Format a symbol for display, handling file-level symbols gracefully.

    File-level symbols (kind="file") represent module-level code (imports,
    top-level statements). Instead of showing the raw symbol ID like
    "python:/path/to/file.py:1-1:file:file", we show "<module level>".

    Args:
        node: The symbol node dict, or None if not found.
        fallback_id: The raw symbol ID to use as fallback.

    Returns:
        A human-readable display name for the symbol.
    """
    if node is None:
        # Node not found - check if fallback_id looks like a file-level symbol
        # Format: {lang}:{path}:{start}-{end}:{name}:{kind}
        if fallback_id.endswith(":file:file"):
            return "<module level>"
        return fallback_id

    kind = node.get("kind", "")
    name = node.get("name", "")

    # File-level symbols have kind="file" and name="file"
    if kind == "file" and name == "file":
        return "<module level>"

    # Normal symbol - use the name, falling back to ID if empty
    return name if name else fallback_id


def _extract_path_from_symbol_id(symbol_id: str) -> str:
    """Extract the file path from a symbol ID.

    Symbol ID format: {lang}:{path}:{start}-{end}:{name}:{kind}
    Example: python:/home/user/project/src/main.py:1-10:foo:function

    Args:
        symbol_id: The full symbol ID string.

    Returns:
        The file path extracted from the ID, or empty string if parsing fails.
    """
    if not symbol_id:
        return ""

    # Split on first colon to separate language from rest
    parts = symbol_id.split(":", 1)
    if len(parts) < 2:
        return ""

    rest = parts[1]  # Everything after "lang:"

    # The path ends before the line range (e.g., ":1-10:")
    # Find the pattern ":digits-digits:" from the end
    import re
    match = re.search(r":(\d+-\d+):[^:]+:[^:]+$", rest)
    if match:
        # Everything before the match is the path
        return rest[: match.start()]

    return ""


def _sanitize_filename_part(s: str, max_len: int = 50) -> str:
    """Sanitize a string for use in a filename.

    Replaces unsafe characters and truncates to max_len.
    """
    import re
    # Replace non-alphanumeric (except dash, underscore, dot) with underscore
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", s)
    # Collapse multiple underscores
    safe = re.sub(r"_+", "_", safe)
    # Strip leading/trailing underscores
    safe = safe.strip("_")
    return safe[:max_len] if safe else "unnamed"


def _handle_files_mode(
    args: argparse.Namespace,
    nodes: List[Symbol],
    edges: List[Edge],
    repo_root: Path,
) -> int:
    """Handle --files mode: find files that depend on changed files.

    This is used for smart test selection. Given a list of changed files,
    finds all symbols in those files, performs reverse slices to find
    dependent code, and outputs the list of dependent file paths.

    Args:
        args: Parsed command-line arguments (needs args.files, args.output)
        nodes: All symbols from the behavior map
        edges: All edges from the behavior map
        repo_root: Repository root path

    Returns:
        0 on success, 1 on error
    """
    from .graph_rows import dependent_files

    # Read changed files from the input file
    files_path = Path(args.files)
    if not files_path.exists():
        print(f"Error: Files list not found: {args.files}", file=sys.stderr)
        return 1

    changed_files = [
        line.strip()
        for line in files_path.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    if not changed_files:
        print("No changed files in input", file=sys.stderr)
        return 1

    # Edge index for reverse traversal (target -> sources). The walk itself
    # (seeding by path, the hop limit, which file a visit names) is
    # graph_rows.dependent_files, shared with the walk over a STORED graph so
    # the two cannot answer differently.
    reverse_edge_index: Dict[str, List[str]] = {}
    for edge in edges:
        reverse_edge_index.setdefault(edge.dst, []).append(edge.src)
    max_hops = getattr(args, "max_hops", None) or 10  # Generous default for test selection
    output_lines = dependent_files(
        changed_files, [(node.id, node.path) for node in nodes], reverse_edge_index, max_hops)

    # Write output
    output_text = "\n".join(output_lines)
    if output_text:
        output_text += "\n"

    if args.output:
        output_path = Path(args.output)
        user_out_mkdir(output_path.parent, parents=True, exist_ok=True)
        user_out_write(output_path, output_text)
        print(f"[hypergumbo slice --files] Found {len(output_lines)} dependent files")
        print(f"  Output: {output_path}")
    else:
        # Write to stdout
        sys.stdout.write(output_text)

    return 0


def _warn_in_progress_catalogs(languages: Iterable[str]) -> List[str]:
    """Warn (to stderr, once per language) that an io_primitives catalog
    marked ``status: in_progress`` may yield incomplete io-boundary results —
    so a zero-match outcome is not silently read as "no I/O here" (WI-najil).

    Returns the warned languages (for testability). Shared by the three
    catalog consumers so the disclosure fires uniformly: ``io-boundaries``,
    ``verify-claims``, and ``slice --io-boundary``.
    """
    from .io_boundary import in_progress_languages

    warned = in_progress_languages(languages)
    for lang in warned:
        print(
            f"⚠  io_primitives catalog for {lang!r} is in_progress — "
            f"io-boundary results for {lang!r} may be incomplete.",
            file=sys.stderr,
        )
    return warned


def _warn_overlay_only_catalogs(catalogs: Mapping[str, Any]) -> List[str]:
    """Say when a language's ONLY I/O rows are overlay rows (WI-guhuv).

    A language with no shipped catalogue takes its overlay rows -- the
    user's project-local ones, and a shipped community default such as
    Ruby's ActiveRecord overlay (WI-fivor) -- which classify its calls. What they cannot do is stand for the
    language's stdlib: they cite no provenance and date no module the user did
    not date, so a call they do not name stays unclassified and withholds a
    clean verdict. Said on stderr beside the in-progress notice so that an
    overlay-only language never reads as a catalogued one.

    Returns the warned languages (for testability), once each even when an
    alias keys the same catalogue twice.
    """
    warned = sorted({
        cat.language for cat in catalogs.values()
        if getattr(cat, "overlay_only", False)
    })
    for lang in warned:
        print(
            f"⚠  {lang!r} ships no I/O primitive catalogue: its I/O is "
            f"classified only by the overlay rows loaded above, "
            f"and a call they do not name is unclassified.",
            file=sys.stderr,
        )
    return warned


def _warn_default_overlays(languages: Iterable[str]) -> List[str]:
    """Say LOUDLY that unvouched rows were loaded (ADR-0047 ruling 6).

    The ruling that admits these rows is CONDITIONAL — hypergumbo may ship
    third-party rows it does not vouch for, loaded by default, *provided a run
    that loads them says so in default human output*. A JSON field alone does
    not satisfy it, so this stderr notice is the thing the permission rests
    on, not a convenience.

    Shaped after :func:`_warn_in_progress_catalogs` and called beside it in
    :func:`_resolve_io_catalogs`, which the three commands share, so the
    disclosure fires uniformly across ``io-boundaries``, ``verify-claims`` and
    ``slice --io-boundary``.

    Names the FILE and its ``retrieved`` DATE because that is what makes the
    claim checkable rather than merely asserted: a reader can look at the rows
    and judge whether the upstream API has moved since anyone checked.

    Returns the warned languages (for testability), one entry per language
    rather than per file.
    """
    from .io_boundary import default_overlays

    warned: List[str] = []
    for lang in sorted(set(languages)):
        overlays = default_overlays(lang)
        if not overlays:
            continue
        warned.append(lang)
        named = ", ".join(
            f"{o.path.name} (retrieved {o.retrieved})" for o in overlays
        )
        # Every command that prints this honours both remedies: they all
        # assemble their catalogues through ``_resolve_io_catalogs``.
        remedy = (
            " Override them in $XDG_CONFIG_HOME/hypergumbo/io_primitives.d/, "
            "or omit them with --no-default-overlays."
        )
        print(
            f"⚠  {lang!r}: loaded community I/O rows hypergumbo does "
            f"not vouch for — {named}.{remedy}",
            file=sys.stderr,
        )
    return warned


def _rehydrate_io_boundary_edges(raw_edges: list) -> list:
    """Rebuild lightweight edge objects for the consumer-time io-boundary
    classification, preserving ``is_resolved`` + ``dst_ref`` (WI-kumol).

    ``compute_boundary_map`` reads ``edge.dst_ref`` (the structured
    external-target lookup, WI-tihup) and ``edge.meta`` (the ADR-0028 receiver
    gate keys on its call construct); it does not read ``is_resolved``
    (INV-toguh), which is kept so the object carries what ``Edge`` does. Both
    CLI commands that load a *persisted* behavior_map — ``io-boundaries`` and
    ``verify-claims`` — must reconstruct these from the serialized edge dict.
    Without ``dst_ref`` the lookup falls back to the dst id's path slot.
    ``is_resolved`` defaults to True and ``dst_ref`` to
    None so an older map lacking the keys classifies as the classifier always
    has for such edges. (The ``slice --io-boundary`` path does not use this
    facade — it operates on real ``Edge`` objects.)
    """
    from dataclasses import dataclass as _dc

    @_dc
    class _IoBoundaryEdge:
        src: str
        dst: str
        edge_type: str
        meta: Optional[Dict[str, Any]] = None
        is_resolved: bool = True
        dst_ref: Optional[ExternalRef] = None

    return [
        _IoBoundaryEdge(
            src=e.get("src", ""),
            dst=e.get("dst", ""),
            edge_type=e.get("type", ""),
            meta=dict(e.get("meta", {})) if e.get("meta") else None,
            is_resolved=e.get("is_resolved", True),
            dst_ref=ExternalRef.from_dict(e["dst_ref"]) if e.get("dst_ref") else None,
        )
        for e in raw_edges
    ]


def _apply_io_boundary_filter(
    result: Any, nodes: list, edges: list, category: str,
    *, args: argparse.Namespace, repo_root: "Path | None",
) -> int:
    """Filter ``result`` in place to edges reaching the named I/O boundary
    ``category``, computed ephemerally.

    io-boundary is not a persisted field (WI-fakuv / WI-puvun):
    ``compute_boundary_map`` derives it on demand and stamps
    ``meta['io_boundary']`` onto the slice's edges *in memory*. We keep only the
    edges that reach ``category`` -- by :func:`io_boundary.boundaries_of`, the
    same reading ``io-boundaries`` makes, so a call true for two boundaries is
    kept for both (WI-votat) -- plus their endpoint nodes and the slice's entry
    nodes, and return the count of kept edges. This is the slice-scoped,
    on-demand twin of ``hypergumbo io-boundaries``.

    The catalogues come from :func:`_resolve_io_catalogs`, the resolver
    io-boundaries and verify-claims call, so ``slice`` reads the same overlays
    (the user's ``io_primitives.d``, ``config.toml``, an opted-in
    ``.hypergumbo.toml``, ``--io-primitives``), honours
    ``--no-default-overlays``, and prints the same notices (WI-tobit). A bad
    overlay raises :class:`~.io_boundary.IoPrimitiveOverlayError` for
    ``cmd_slice`` to report.
    """
    from .io_boundary import boundaries_of, compute_boundary_map

    catalogs = _resolve_io_catalogs(
        args, {n.language for n in nodes}, repo_root=repo_root,
    ).catalogs
    slice_edge_ids = set(result.edge_ids)
    slice_edges = [e for e in edges if e.id in slice_edge_ids]
    # Stamps meta['io_boundary'] on slice_edges in place (consumer-time).
    compute_boundary_map(slice_edges, catalogs)
    kept_edge_ids = {
        e.id for e in slice_edges if category in boundaries_of(e.meta)
    }
    keep_nodes = set(result.entry_nodes)
    for edge in slice_edges:
        if edge.id in kept_edge_ids:
            keep_nodes.add(edge.src)
            keep_nodes.add(edge.dst)
    result.edge_ids = {eid for eid in result.edge_ids if eid in kept_edge_ids}
    result.node_ids = {nid for nid in result.node_ids if nid in keep_nodes}
    return len(result.edge_ids)


def add_schema_envelope(
    payload: Mapping[str, Any], *, view: str, schema_version: str
) -> dict[str, Any]:
    """Wrap a read-view JSON payload in the canonical top-level envelope.

    The single source of the CLI read-view wire shape (WI-gogif / cli-output
    F1). Per spec Appendix C ("Schema compatibility contract") the envelope is
    ``schema_version`` + ``view`` with the payload **spread at top level** — NOT
    nested under a ``data`` key. ``schema_version`` is per-view (each read view
    carries its own: a substrate echo, a wire constant, or a placeholder), so
    the caller passes the value that view emits; this helper does not unify them
    (that is a separate, breaking version-policy change — WI-bobog). Key order
    is ``schema_version``, ``view``, then payload keys.

    (The ``io-boundaries`` view is deliberately NOT wrapped here: its frozen
    wire contract omits ``view`` and carries its own ``IO_BOUNDARIES_SCHEMA_VERSION``.)
    """
    return {"schema_version": schema_version, "view": view, **payload}


def _read_view_wants_json(args: argparse.Namespace) -> bool:
    """True when a read subcommand should emit JSON rather than text.

    Unifies the two flag spellings a JSON-capable read view may carry
    (WI-kitud): the canonical ``--format json`` shared with the other read
    views (``cache-status`` / ``catalog`` / ``config`` / ``dead-code-maybe`` /
    ``repeat-finder`` / ``routes`` / ``test-coverage`` and more) and the
    ``--json`` boolean, a back-compat
    alias on ``io-boundaries`` / ``verify-claims``.
    Either selects JSON; ``--json`` wins when both are present. ``getattr`` defaults keep this safe for the many in-process
    tests that build a bare ``FakeArgs`` without a ``format`` attribute.
    """
    return (
        getattr(args, "format", "text") == "json"
        or getattr(args, "json_output", False)
    )


def _own_go_program_mains(
    entrypoints: List[Any], symbols: Dict[str, Symbol], repo_root: Path,
) -> List[Any]:
    """The program starts that build the repository's own Go binary.

    ``slice --entry auto`` prefers these over every other entry point. A
    repository holds tool mains beside its program (podman's binding
    generator, lazygit's test injector, forgejo's ``build/`` scripts), and
    a tool that calls many functions directly outscores a program whose
    ``main`` is a thin wrapper. What tells them apart is the build, not the
    call graph: Go names a main package's binary after its directory (the
    module root's after the module path), so the binary carrying the root
    go.mod's module name is the repository's own program
    (``entrypoints.builds_go_module_binary``).

    A main counts when it is a program start in production code
    (``path_rank_penalties`` empty), its file is in a build
    (``go_build_ignored`` false), the nearest go.mod above it is the one at
    ``repo_root`` (a nested go.mod is another module, kserve's ``qpext``),
    and its directory builds that module's binary. Empty when there is no
    go.mod at ``repo_root`` or no main matches; the pick is then the
    score's alone.
    """
    module_path = own_package_name(repo_root / "go.mod")
    if module_path is None:
        return []
    own: List[Any] = []
    for ep in entrypoints:
        sym = symbols[ep.symbol_id]
        if (
            ep.kind not in PROGRAM_START_KINDS
            or sym.language != "go"
            or path_rank_penalties(sym)
            or go_build_ignored(sym)
        ):
            continue
        # Node paths are relative to the repository root (the map's contract).
        package_dir = Path(sym.path).parent
        if any(
            (repo_root / d / "go.mod").is_file()
            for d in (package_dir, *package_dir.parents) if d != Path(".")
        ):
            continue  # a nested go.mod: another module's binary
        if builds_go_module_binary(
            "" if package_dir == Path(".") else package_dir.as_posix(), module_path,
        ):
            own.append(ep)
    return own


@_restores_declaration
def cmd_slice(args: argparse.Namespace) -> int:
    """Execute the slice command."""
    path_arg = Path(args.path).resolve()
    out_path_arg = args.out  # None when --out omitted → auto-name (INV-fapid)

    # Smart detection: if path is a .json file, treat it as --input automatically
    # This provides better UX: `hypergumbo slice results.json` just works
    if path_arg.suffix == ".json" and path_arg.is_file() and not args.input:
        args.input = str(path_arg)
        # Use parent directory as repo_root (or cwd if file is in cwd)
        repo_root = path_arg.parent if path_arg.parent != Path.cwd() else Path.cwd()
    else:
        repo_root = path_arg

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    behavior_map = _load_command_substrate(input_path)

    # Reconstruct Symbol and Edge objects from the behavior map
    nodes = [Symbol.from_dict(n) for n in behavior_map.get("nodes", [])]
    edges = [_edge_from_dict(e) for e in behavior_map.get("edges", [])]

    # Handle --files mode: find all files that depend on changed files
    # Used for smart test selection
    if getattr(args, "files", None):
        return _handle_files_mode(args, nodes, edges, repo_root)

    # Handle --list-entries: show detected entrypoints and exit
    if args.list_entries:
        entrypoints = detect_entrypoints(nodes, edges, repo_root=repo_root)

        # Apply --exclude-tests and --max-tier filters to entrypoint list
        # Build lookup from symbol_id to Symbol for filtering
        symbol_lookup: Dict[str, Symbol] = {node.id: node for node in nodes}
        exclude_tests = getattr(args, "exclude_tests", False)
        max_tier = getattr(args, "max_tier", None)

        filtered_entrypoints = []
        for ep in entrypoints:
            sym = symbol_lookup.get(ep.symbol_id)
            if sym is None:
                continue  # pragma: no cover - symbol should exist

            # Filter out test code if --exclude-tests (checks both path and annotations)
            if exclude_tests and sym.path and _is_test_node(sym.path, sym.meta):
                continue  # pragma: no cover - test penalty in detect_entrypoints filters first

            # Filter out entries with tier > max_tier if --max-tier set
            if max_tier is not None and sym.supply_chain_tier > max_tier:
                continue

            filtered_entrypoints.append(ep)

        if not filtered_entrypoints:
            filter_msg = ""
            if exclude_tests:
                filter_msg += " (--exclude-tests active)"
            if max_tier is not None:
                filter_msg += f" (--max-tier {max_tier} active)"
            print(f"[hypergumbo slice] No entrypoints detected{filter_msg}")
        else:
            filter_msg = ""
            if exclude_tests:
                filter_msg += " [excluding tests]"
            if max_tier is not None:
                filter_msg += f" [max-tier {max_tier}]"
            print(f"[hypergumbo slice] Detected {len(filtered_entrypoints)} entrypoint(s){filter_msg}:")
            for ep in filtered_entrypoints:
                print(f"  [{ep.kind.value}] {ep.label} (confidence: {ep.confidence:.2f})")
                print(f"    {ep.symbol_id}")
        _print_output_summary("slice --list-entries", stdout_output=True)
        return 0

    # Handle --entry auto: use detected entrypoints
    entry = args.entry
    if entry == "auto":
        entrypoints = detect_entrypoints(nodes, edges, repo_root=repo_root)

        # Apply --exclude-tests and --max-tier filters to entry candidates
        exclude_tests = getattr(args, "exclude_tests", False)
        max_tier = getattr(args, "max_tier", None)
        if exclude_tests or max_tier is not None:
            symbol_lookup = {node.id: node for node in nodes}
            filtered = []
            for ep in entrypoints:
                sym = symbol_lookup.get(ep.symbol_id)
                if sym is None:
                    continue  # pragma: no cover
                if exclude_tests and sym.path and _is_test_node(sym.path, sym.meta):
                    continue  # pragma: no cover - test penalty in detect_entrypoints filters first
                if max_tier is not None and sym.supply_chain_tier > max_tier:
                    continue
                filtered.append(ep)
            entrypoints = filtered

        if not entrypoints:
            print("Error: No entrypoints detected. Use --entry to specify manually.",
                  file=sys.stderr)
            return 1

        # Score entries by both confidence and graph connectivity
        # Well-connected entries produce richer slices
        edge_src_counts: Dict[str, int] = {}
        for e in edges:
            edge_src_counts[e.src] = edge_src_counts.get(e.src, 0) + 1

        # Program starts are canonical application roots and should be
        # preferred over route handlers that may have more edges but
        # lead to dead ends (route-node edges rather than useful call edges).
        # The same kinds the entry list puts first among ties: the
        # program-start role of the entrypoint-kind registry (a guard-only
        # __main__.py is a root too, WI-tuvun; so is Electron's main script).
        _MAIN_KINDS = PROGRAM_START_KINDS

        auto_symbols: Dict[str, Symbol] = {node.id: node for node in nodes}

        def entry_score(ep: Any) -> float:
            """Score = rank_score * connectivity_boost * kind_boost * path factors.

            connectivity_boost = 1 + log(1 + outgoing_edges)
            kind_boost = 2.0 for a program start, 1.0 otherwise
            path factors = the entry list's own penalties for a test (x 0.1),
            example / utility (x 0.5) or vendored (x 0.3) file
            (``path_rank_penalties``), applied to the WHOLE score.

            In rank_score those penalties act on the base only: the
            connectivity boost is added after them and the score clamps at
            1.0. So a program's main that is a thin wrapper (main -> run)
            sits at 1.0 with two out-edges, while an example main with many
            direct calls climbs back close to it, and a score that
            multiplies by the out-degree again would pick the example.
            Applied to the whole score, the penalty keeps the seed in
            production code whenever production code competes.

            Program starts (``PROGRAM_START_KINDS``, the registry's
            program-start role) get a 2x boost because they are the
            canonical application root.  Route handlers with more edges often point
            to dead-end route nodes rather than useful call chains.

            ADR-0039 ruling 3: keys on rank_score (ranking prominence) — the
            slice auto-entry wants the most prominent entrypoint, not the most
            reliably-detected one.
            """
            out_edges = edge_src_counts.get(ep.symbol_id, 0)
            connectivity_boost = 1 + math.log(1 + out_edges)
            kind_boost = 2.0 if ep.kind in _MAIN_KINDS else 1.0
            score = ep.rank_score * connectivity_boost * kind_boost
            # Entry points are detected from these nodes: the id is there.
            for factor in path_rank_penalties(auto_symbols[ep.symbol_id]):
                score *= factor
            return score

        # The repository's own program first, when its build names one
        # (``_own_go_program_mains``); the score picks among those, or among
        # all entries when there is none.
        own_program = _own_go_program_mains(entrypoints, auto_symbols, repo_root)
        best = max(own_program or entrypoints, key=entry_score)
        entry = best.symbol_id
        out_edges = edge_src_counts.get(entry, 0)
        print(f"[hypergumbo slice] Auto-detected entry: {best.label}")
        print(f"  {entry}")
        if out_edges > 0:
            print(f"  (selected for connectivity: {out_edges} outgoing edges)")

    # Generate output path with entry name when --out is omitted. Keyed on
    # the None default sentinel, NOT the literal "slice.json" string, so an
    # explicit `--out slice.json` is honoured rather than overridden (INV-fapid).
    if out_path_arg is None:
        # Extract short name from entry (e.g., "main" from "python:src/main.py:1-5:main:function")
        entry_parts = entry.split(":")
        short_name = entry_parts[-2] if len(entry_parts) >= 2 else entry_parts[0]
        safe_name = _sanitize_filename_part(short_name)
        # Write to cache dir (like `run`) so slice output doesn't pollute
        # the repo root or bust the results cache via untracked-file hash.
        from .sketch_embeddings import _get_results_cache_dir

        cache_dir = _get_results_cache_dir(repo_root)
        direction = ".reverse" if args.reverse else ""
        out_path = cache_dir / f"slice.{safe_name}{direction}.json"
    else:
        out_path = Path(out_path_arg)

    # Build slice query
    max_tier = getattr(args, "max_tier", None)
    exclude_utility = getattr(args, "exclude_utility", False)
    hub_threshold_raw = getattr(args, "hub_threshold", 50)
    hub_threshold = hub_threshold_raw if hub_threshold_raw else None
    exclude_imports = getattr(args, "exclude_imports", False)
    # When the user doesn't specify --max-hops, leave it as None (unlimited).
    # max_files and hub_threshold are sufficient to bound slice size; an
    # artificial hop limit only causes the slice to undershoot the file budget.
    max_hops = args.max_hops
    query = SliceQuery(
        entrypoint=entry,
        max_hops=max_hops,
        max_files=args.max_files,
        min_confidence=args.min_confidence,
        exclude_tests=args.exclude_tests,
        exclude_utility=exclude_utility,
        reverse=args.reverse,
        max_tier=max_tier,
        language=args.language,
        hub_threshold=hub_threshold,
        exclude_imports=exclude_imports,
        dataflow=getattr(args, "dataflow", False),
    )

    # Perform slice
    try:
        result = slice_graph(nodes, edges, query)
    except AmbiguousEntryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if not result.entry_nodes:
        print(
            f"Error: No symbol found matching '{query.entrypoint}'",
            file=sys.stderr,
        )
        return 1

    # --io-boundary: ephemerally classify the slice's edges by I/O boundary and
    # keep only those reaching the requested category (WI-fakuv filter half).
    io_boundary_filter = getattr(args, "io_boundary", None)
    if io_boundary_filter is not None:
        from .io_boundary import KNOWN_IO_BOUNDARIES

        if io_boundary_filter not in KNOWN_IO_BOUNDARIES:
            print(
                f"Error: unknown --io-boundary category '{io_boundary_filter}'. "
                f"Valid: {', '.join(sorted(KNOWN_IO_BOUNDARIES))}",
                file=sys.stderr,
            )
            return 2
        from .io_boundary import IoPrimitiveOverlayError

        try:
            kept = _apply_io_boundary_filter(
                result, nodes, edges, io_boundary_filter,
                args=args, repo_root=repo_root,
            )
        except IoPrimitiveOverlayError as exc:
            # A bad overlay is bad input, as in io-boundaries: never a slice
            # that silently classified with fewer rows than asked for.
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(
            f"[hypergumbo slice] --io-boundary {io_boundary_filter}: "
            f"{kept} edge(s) reach this boundary"
        )

    # Rank slice nodes by importance (centrality + tier weighting).
    # For reverse slices, downweight test file callers so production callers
    # rank higher — matches the 90% entrypoint penalty (0.1 multiplier).
    test_weight = 0.1 if query.reverse else None
    ranked_node_ids = rank_slice_nodes(
        result, nodes, edges, first_party_priority=True, test_weight=test_weight,
    )

    # Build output with ranked node ordering
    feature_dict = result.to_dict()
    feature_dict["node_ids"] = ranked_node_ids  # Replace with ranked order

    # --group-by-module validation and implied flags
    group_by_module = getattr(args, "group_by_module", False)
    if group_by_module and getattr(args, "flat", False):
        print("Error: --group-by-module cannot be used with --flat", file=sys.stderr)
        return 1

    # --flat and --group-by-module both imply --inline
    use_inline = (
        getattr(args, "inline", False)
        or getattr(args, "flat", False)
        or group_by_module
    )

    # If --inline (or --flat), include full node/edge objects for self-contained output
    if use_inline:
        # Filter nodes and edges from behavior map to include only those in slice
        node_ids_set = set(result.node_ids)
        edge_ids_set = set(result.edge_ids)

        # Build lookup for ordering inline nodes by rank
        node_rank = {nid: i for i, nid in enumerate(ranked_node_ids)}

        # Get inline nodes and sort by rank
        inline_nodes = [
            n for n in behavior_map.get("nodes", [])
            if n.get("id") in node_ids_set
        ]
        inline_nodes.sort(key=lambda n: node_rank.get(n.get("id", ""), 999999))

        feature_dict["edges"] = [
            e for e in behavior_map.get("edges", [])
            if e.get("id") in edge_ids_set
        ]

        if group_by_module:
            # Group nodes by file path
            modules: dict[str, list[dict[str, Any]]] = {}
            for node in inline_nodes:
                path = node.get("path", "<unknown>")
                modules.setdefault(path, []).append(node)

            # Sort modules by best rank (module with highest-ranked node first)
            sorted_modules = dict(sorted(
                modules.items(),
                key=lambda item: node_rank.get(item[1][0].get("id", ""), 999999),
            ))

            feature_dict["modules"] = {
                path: {"node_count": len(mod_nodes), "nodes": mod_nodes}
                for path, mod_nodes in sorted_modules.items()
            }

            # Build module-level edge summary (cross-file only)
            node_to_module = {
                n.get("id", ""): path
                for path, mod_nodes in sorted_modules.items()
                for n in mod_nodes
            }
            module_edge_counts: dict[tuple[str, str], dict[str, Any]] = {}
            for e in feature_dict.get("edges", []):
                src_mod = node_to_module.get(e.get("src", ""))
                dst_mod = node_to_module.get(e.get("dst", ""))
                if src_mod and dst_mod and src_mod != dst_mod:
                    key = (src_mod, dst_mod)
                    if key not in module_edge_counts:
                        module_edge_counts[key] = {"count": 0, "types": set()}
                    module_edge_counts[key]["count"] += 1
                    module_edge_counts[key]["types"].add(e.get("type", ""))
            feature_dict["module_edges"] = [
                {
                    "src_module": s,
                    "dst_module": d,
                    "count": info["count"],
                    "types": sorted(info["types"]),
                }
                for (s, d), info in sorted(module_edge_counts.items())
            ]
        else:
            feature_dict["nodes"] = inline_nodes

    # If --flat, output simple structure (nodes/edges at top level)
    # Otherwise, use standard wrapper structure
    if getattr(args, "flat", False):
        output = {
            "nodes": feature_dict["nodes"],
            "edges": feature_dict["edges"],
        }
    else:
        output = add_schema_envelope(
            {"feature": feature_dict},
            view="slice",
            schema_version=behavior_map.get("schema_version", "0.1.0"),
        )

    # Write output
    user_out_mkdir(out_path.parent, parents=True, exist_ok=True)
    user_out_open_json_dump(out_path, output)

    mode = "reverse" if args.reverse else "forward"
    print(f"[hypergumbo slice] Wrote {mode} slice to {out_path}")
    print(f"  entry: {entry}")
    print(f"  nodes: {len(result.node_ids)}")
    print(f"  edges: {len(result.edge_ids)}")
    if group_by_module:
        print(f"  modules: {len(feature_dict.get('modules', {}))}")
    if result.limits_hit:
        print(f"  limits hit: {', '.join(result.limits_hit)}")
        # The flag alone hides how much the limit cost; print the frontier
        # it stopped (a lower bound -- see slice._limits_detail; WI-mibuj).
        for limit, counts in result.limits_detail.items():
            line = (
                f"    {limit} (cap {counts['cap']}): "
                f"{counts['nodes_omitted']} node(s), "
                f"{counts['edges_omitted']} edge(s), "
                f"{counts['files_omitted']} file(s) omitted at the frontier"
            )
            if "nodes_not_expanded" in counts:
                line += f"; {counts['nodes_not_expanded']} node(s) not expanded"
            print(line)

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    # Include generated analysis files + the slice output
    all_artifacts = (generated_files + [input_path, out_path]) if not was_cached else [input_path, out_path]
    _print_output_summary("slice", artifacts=all_artifacts, cached_artifacts=cached_set)

    return 0


@_restores_declaration
def cmd_search(args: argparse.Namespace) -> int:
    """Search for symbols by name pattern."""
    repo_root = Path(args.path).resolve()

    # Reject an empty / whitespace-only pattern (e.g. a shell-eaten arg like
    # an unquoted `|`) up front. An empty pattern is a substring of every
    # name, so it would silently match all symbols — a degenerate input that
    # fails fast (exit 2) like other invalid CLI input (WI-kopon).
    if not args.pattern.strip():
        print("Error: search pattern cannot be empty.", file=sys.stderr)
        return 2

    # --language / --kind are case-insensitive, uniform with the documented
    # case-insensitive positional pattern (WI-runos). Fold to the registry's
    # canonical lowercase before validation + comparison so `--language PYTHON`
    # matches `python` instead of rejecting as "not a known language".
    if args.language:
        args.language = args.language.lower()
    if args.kind:
        args.kind = args.kind.lower()

    # Reject invalid --language / --kind filter values up front -- before
    # the (potentially auto-running) analysis -- so a typo
    # or non-language/non-kind errors loudly (exit 2) instead of silently
    # returning "No symbols found" (exit 0), which is indistinguishable from a
    # real empty result (WI-furop, INV-fabov).
    if args.language:
        from .catalog import all_known_languages
        rc = _reject_unknown_choice(
            args.language, all_known_languages(),
            subcommand="search", noun="language",
        )
        if rc is not None:
            return rc
    if args.kind:
        from .symbol_kinds import all_symbol_kind_names
        rc = _reject_unknown_choice(
            args.kind, all_symbol_kind_names(),
            subcommand="search", noun="symbol kind",
        )
        if rc is not None:
            return rc

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])

    # Search pattern (case-insensitive substring match)
    pattern = args.pattern.lower()
    matches = []

    for node in nodes:
        # Skip synthetic boundary nodes — they have no source location
        # and would surface as confusing "<external>" rows. Users searching
        # for `urlopen` want their fetch() call site, not the placeholder.
        if is_external_boundary(node):
            continue
        name = node.get("name", "")
        # Check if pattern matches name (fuzzy substring match)
        if pattern in name.lower():
            # Apply filters
            if args.kind and node.get("kind") != args.kind:
                continue
            if args.language and node.get("language") != args.language:
                continue
            matches.append(node)

    # Apply limit. The header reports the TOTAL match count, taken before
    # truncation, so it does not show min(total, limit) (INV-toniv).
    # The argparse type factory rejects limit < 1; the bool() guard keeps a
    # caller-supplied None/0 (e.g. tests) meaning "no limit".
    total = len(matches)
    truncated = bool(args.limit) and total > args.limit
    if truncated:
        matches = matches[: args.limit]

    # Output results
    if not matches:
        print(f"No symbols found matching '{args.pattern}'")
        return 0

    if truncated:
        print(
            f"Found {total} symbol(s) matching '{args.pattern}' "
            f"(showing {args.limit}):\n"
        )
    else:
        print(f"Found {total} symbol(s) matching '{args.pattern}':\n")
    for node in matches:
        name = _format_symbol_display_name(node, node.get("id", ""))
        kind = node.get("kind", "")
        lang = node.get("language", "")
        path = node.get("path", "")
        span = node.get("span") or {}
        line = span.get("start_line", 0)

        print(f"  {name} ({kind})")
        print(f"    {path}:{line}")
        print(f"    language: {lang}")
        print()

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "search",
        artifacts=artifacts,
        stdout_output=True,
        cached_artifacts=cached_set,
    )
    return 0


# HTTP methods that indicate API routes
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


# Endpoint-shaped node kinds that aren't HTTP routes but live in the same
# "entrypoint to the codebase" mental space. Used by ``cmd_routes`` to hint
# at related kinds when the routes list is empty — without this, a repo with
# only websocket_endpoint or mq_subscriber nodes would print "No API routes
# found" with no signal that any endpoints were detected at all. WI-tidip.
_RELATED_ENDPOINT_KINDS: tuple[str, ...] = (
    "websocket_endpoint",
    "graphql_resolver",
    "db_query",
    "event_publisher",
    "event_subscriber",
    "mq_publisher",
    "mq_subscriber",
    "http_client",
    "subprocess_call",
)


def _count_related_endpoint_kinds(
    nodes: Sequence[Mapping[str, Any]],
) -> list[tuple[str, int]]:
    """Count nodes by kind for the endpoint-shaped fallback hint.

    Returns a list of ``(kind, count)`` tuples in the canonical order
    declared in ``_RELATED_ENDPOINT_KINDS``, omitting kinds with zero
    matches. Returns an empty list when no related nodes are present so
    callers can leave the existing single-line message unchanged.

    Every value but ``db_query`` and ``subprocess_call`` is a framework role,
    carried in ``meta["framework_role"]=<value>`` (ADR-0027; audit-findings
    0013). The matching here checks ``meta.framework_role`` first, falling
    back to ``kind``. ``db_query`` and ``subprocess_call`` nodes are
    ``kind="call_site"`` with ``meta["call_kind"]``, so neither check counts
    them.
    """
    counts: dict[str, int] = dict.fromkeys(_RELATED_ENDPOINT_KINDS, 0)
    for node in nodes:
        framework_role = (node.get("meta") or {}).get("framework_role")
        kind = node.get("kind")
        bucket = framework_role if framework_role in counts else kind
        if bucket in counts:
            counts[bucket] += 1
    return [(k, c) for k in _RELATED_ENDPOINT_KINDS if (c := counts[k]) > 0]


def _route_json_record(route: Mapping[str, Any]) -> dict[str, Any]:
    """Build a structured route record for ``routes --format json`` (INV-jutuj).

    Mirrors the field-extraction the text renderer does (route-marker symbols
    carry authoritative ``meta.route_path``/``http_method``; concept-enriched
    symbols carry them under ``meta.concepts[].path``/``method``), so the JSON
    and text views agree on what each route is.
    """
    meta = route.get("meta") or {}
    route_path = None
    method = None
    controller_action = None
    if meta.get("framework_role") == "route":
        route_path = meta.get("route_path")
        method = meta.get("http_method") or protocol_method_token(meta.get("route_protocol"))
    if route_path is None:
        for concept in meta.get("concepts", []) or []:
            if isinstance(concept, dict) and concept.get("concept") == "route":
                route_path = concept.get("path")
                method = concept.get("method")
                controller_action = concept.get("controller_action")
                break
    if controller_action is None:
        controller_action = meta.get("controller_action")
    return {
        "id": route.get("id", ""),
        "name": route.get("name", ""),
        "path": route.get("path", ""),
        "language": route.get("language"),
        "span": route.get("span") or {},
        "method": (method or "").upper(),
        "route_path": route_path,
        "controller_action": controller_action,
    }


@_restores_declaration
def cmd_routes(args: argparse.Namespace) -> int:
    """Display API routes/endpoints from the behavior map."""
    repo_root = Path(args.path).resolve()

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])


    # Find route handlers - symbols with route concepts in meta.concepts
    # OR symbols carrying meta.framework_role == "route" (analyzers emit
    # route markers directly; the kind is "function" per the ADR-0027 fold).
    # Tests are excluded by default; --include-tests opts in (WI-godos).
    # The --exclude-tests flag is kept as a no-op alias for backward
    # compatibility with existing scripts.
    exclude_tests = not getattr(args, "include_tests", False)
    routes: list[dict[str, Any]] = []
    for node in nodes:
        is_route = False

        # Check 1: concept enrichment (YAML patterns)
        meta = node.get("meta") or {}
        concepts = meta.get("concepts", [])
        for concept in concepts:
            if isinstance(concept, dict) and concept.get("concept") == "route":
                is_route = True
                break

        # Check 2: the route marker analyzers stamp directly on the symbol
        if not is_route and (node.get("meta") or {}).get("framework_role") == "route":
            is_route = True

        if is_route:
            # Apply language filter
            if args.language and node.get("language") != args.language:
                continue
            # Exclude routes from test files unless --include-tests is set:
            # test directories can hold most of a repo's route registrations.
            if exclude_tests and _is_test_node(node.get("path", ""), node.get("meta")):
                continue
            routes.append(node)

    # Deduplicate routes by (method, path, file).  Routes from different
    # files are always kept even if they share the same (method, path) —
    # they represent different registrations (e.g. v1 deprecation vs v2
    # go-swagger handlers).  Within a file, only the first entry for each
    # (method, path) is shown.
    seen_route_keys: set[str] = set()
    deduped_routes: list[dict[str, Any]] = []
    for node in routes:
        meta = node.get("meta") or {}
        route_path = None
        method = None
        # For route-marker symbols, always use meta.route_path/http_method.
        # These are the authoritative values from the analyzer.  Concept
        # enrichment (Phase 3) can attach multiple concepts with different
        # methods when a handler is reused across GET/POST — using the
        # concept method would cause dedup collisions.
        if (node.get("meta") or {}).get("framework_role") == "route":
            route_path = meta.get("route_path")
            method = meta.get("http_method") or protocol_method_token(meta.get("route_protocol"))
        if route_path is None:
            for concept in meta.get("concepts", []):
                if isinstance(concept, dict) and concept.get("concept") == "route":
                    route_path = concept.get("path")
                    method = concept.get("method")
                    break
        if route_path and method:
            key = f"{method.upper()}:{route_path}:{node.get('path', '')}"
            if key in seen_route_keys:
                continue
            seen_route_keys.add(key)
        deduped_routes.append(node)
    routes = deduped_routes

    # JSON output (parity with test-coverage / dead-code-maybe; INV-jutuj).
    # Handles empty and non-empty uniformly; the run summary goes to stderr so
    # stdout stays pure JSON.
    if getattr(args, "format", "text") == "json":
        output = add_schema_envelope(
            {"routes": [_route_json_record(r) for r in routes]},
            view="routes",
            schema_version=READ_VIEW_SCHEMA_VERSION,
        )
        print(json.dumps(output, indent=2))
        cached_set = {input_path} if was_cached else set()
        artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
        _print_output_summary(
            "routes", artifacts=artifacts, stdout_output=True,
            file=sys.stderr, cached_artifacts=cached_set,
        )
        return 0

    if not routes:
        print("No API routes found in the behavior map.")
        related_counts = _count_related_endpoint_kinds(nodes)
        if related_counts:
            print()
            print("The behavior map contains other endpoint-shaped symbols:")
            for kind, count in related_counts:
                print(f"  - {count} {kind} node(s)")
            print()
            print(
                "To inspect them, view the JSON output (`hypergumbo survey`) "
                "or use `hypergumbo explain <name>`."
            )
        cached_set = {input_path} if was_cached else set()
        artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
        _print_output_summary(
            "routes", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
        )
        return 0

    # Group routes by path
    routes_by_path: dict[str, list[dict[str, Any]]] = {}
    for route in routes:
        path = route.get("path", "unknown")
        if path not in routes_by_path:
            routes_by_path[path] = []
        routes_by_path[path].append(route)

    # Output routes grouped by file
    total_routes = len(routes)
    print(f"Found {total_routes} API route(s):\n")

    def _route_sort_key(route: Mapping[str, Any]) -> tuple[Any, str, Any]:
        # Stable within-file order. Sort by (start_line, method, route_path)
        # so the same logical routes render identically across full vs
        # compact behavior maps (compact reorders nodes by centrality, which
        # must not leak into the routes display; WI-jajas).
        span = route.get("span") or {}
        meta = route.get("meta", {}) or {}
        method = (meta.get("http_method") or protocol_method_token(meta.get("route_protocol")) or "") if meta.get("framework_role") == "route" else ""
        route_path = meta.get("route_path") or ""
        if not method:
            for concept in meta.get("concepts", []) or []:
                if isinstance(concept, dict) and concept.get("concept") == "route":
                    method = concept.get("method") or method
                    route_path = route_path or (concept.get("path") or "")
                    break
        return (span.get("start_line", 0), (method or "").upper(), route_path)

    for file_path in sorted(routes_by_path.keys()):
        file_routes = sorted(routes_by_path[file_path], key=_route_sort_key)
        print(f"{file_path}:")
        for route in file_routes:
            name = route.get("name", "")
            span = route.get("span") or {}
            line = span.get("start_line", 0)
            meta = route.get("meta", {}) or {}

            # Extract route info from direct meta fields (route-marker
            # symbols from analyzers) or concept metadata (YAML enrichment).
            # Route markers use meta.route_path/http_method as the
            # authoritative source — concept methods can be wrong when a
            # handler is shared across multiple HTTP methods.
            route_path = None
            method = None
            controller_action = None
            if (route.get("meta") or {}).get("framework_role") == "route":
                route_path = meta.get("route_path")
                method = meta.get("http_method") or protocol_method_token(meta.get("route_protocol"))
            if route_path is None:
                concepts = meta.get("concepts", [])
                for concept in concepts:
                    if isinstance(concept, dict) and concept.get("concept") == "route":
                        route_path = concept.get("path")
                        method = concept.get("method")
                        controller_action = concept.get("controller_action")
                        break
            # controller_action may also be in top-level meta (Rails routes)
            if controller_action is None:
                controller_action = meta.get("controller_action")

            # Display label: prefer controller_action, fall back to symbol name
            display_target = controller_action or name

            method = method.upper() if method else ""
            if route_path:
                # Normalize: ensure paths start with /
                # (defense-in-depth; framework_patterns already normalizes)
                if route_path and not route_path.startswith("/"):  # pragma: no cover
                    route_path = "/" + route_path
                print(f"  [{method}] {route_path} -> {display_target} (line {line})")
            else:
                print(f"  [{method}] {name} (line {line})")
        print()

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "routes", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
    )
    return 0


def _extract_source_lines(
    repo_root: Path,
    rel_path: str,
    start_line: int,
    end_line: int,
) -> Optional[str]:
    """Extract source code lines from a file.

    Args:
        repo_root: Repository root directory.
        rel_path: Relative path to the source file.
        start_line: Starting line number (1-indexed).
        end_line: Ending line number (1-indexed, inclusive).

    Returns:
        Source code as string, or None if file not found/unreadable.
    """
    file_path = repo_root / rel_path
    if not file_path.exists():
        return None

    try:
        lines = file_path.read_text(errors="replace").splitlines()
        # Convert to 0-indexed, handle out-of-range
        start_idx = max(0, start_line - 1)
        end_idx = min(len(lines), end_line)
        if start_idx >= len(lines):
            return None  # pragma: no cover - out-of-range line numbers
        return "\n".join(lines[start_idx:end_idx])
    except (OSError, IOError):  # pragma: no cover - rare I/O errors
        return None  # pragma: no cover


def _estimate_tokens(text: str) -> int:
    """Estimate token count using shared heuristic from token_budget module.

    Delegates to the shared implementation for consistency across
    sketch, explain, and other commands.

    Args:
        text: Source text to estimate.

    Returns:
        Estimated token count.
    """
    from .selection.token_budget import estimate_tokens as _shared_estimate_tokens
    return _shared_estimate_tokens(text)


# Explain sections partition by edge TYPE, not just direction, so a section's
# label matches the edge semantics of its entries (a "Called by" count must
# mean callers, not callers+containers+instantiators summed; INV-rarol). Maps
# edge_type -> (incoming label, outgoing label). Unmapped types fall back to a
# direction-qualified canonical-name label.
_EXPLAIN_EDGE_LABELS: Dict[str, tuple[str, str]] = {
    "calls": ("Called by", "Calls"),
    "contains": ("Contained by", "Contains"),
    "instantiates": ("Instantiated by", "Instantiates"),
    "references": ("Referenced by", "References"),
    "module_attr_ref": ("Attr-referenced by", "Attr-references"),
    "extends": ("Extended by", "Extends"),
    "implements": ("Implemented by", "Implements"),
    "inherits": ("Inherited by", "Inherits"),
    "overrides": ("Overridden by", "Overrides"),
    "imports": ("Imported by", "Imports"),
    "decorated_by": ("Decorated by", "Decorates"),
    "dispatches_to": ("Dispatched-to by", "Dispatches to"),
    "uses": ("Used by", "Uses"),
}


def _explain_edge_labels(etype: str) -> tuple[str, str]:
    """Return ``(incoming_label, outgoing_label)`` for an edge type (WI-dazob).

    Three cases, in order: a hand-curated friendly label wins; a type that is
    absent from the friendly table but registered in the edge-type registry
    falls back to a direction-qualified canonical-name label (legitimate but
    unstyled); a type registered nowhere is flagged ``unrecognized`` so a
    renamed/old-substrate edge type is not silently presented as a valid
    relationship.
    """
    labels = _EXPLAIN_EDGE_LABELS.get(etype)
    if labels is not None:
        return labels
    from .edge_types import find_edge_type

    if find_edge_type(etype) is not None:
        return (f"Incoming '{etype}'", f"Outgoing '{etype}'")
    return (
        f"Incoming (unrecognized edge type '{etype}')",
        f"Outgoing (unrecognized edge type '{etype}')",
    )


def _render_explain_edge_sections(
    items: Sequence[_ExplainEdgeRow],
    direction: str,
    default_label: str,
    show_provenance: bool,
    nodes_by_id: Dict[str, Dict[str, Any]],
) -> None:
    """Print explain edge sections grouped by edge type (INV-rarol).

    ``items`` are the caller/callee tuples
    ``(in_degree, name, path, line, id, node, edge_type, edge_dict)``.
    ``direction`` is ``"in"`` (incoming) or ``"out"`` (outgoing). Each section
    header names the actual relationship (``Called by`` counts only ``calls``;
    ``Instantiated by`` lists ``instantiates``), so the count matches the
    entries' semantics instead of summing mixed edge types under one direction
    label. Types are rendered in a stable (alphabetical) order.
    """
    if not items:
        print(f"  {default_label}: (none)")
        return
    by_type: Dict[str, list[_ExplainEdgeRow]] = {}
    for it in items:
        by_type.setdefault(it[6] or "", []).append(it)
    for etype in sorted(by_type):
        group = by_type[etype]
        inc_label, out_label = _explain_edge_labels(etype)
        label = inc_label if direction == "in" else out_label
        print(f"  {label} ({len(group)}):")
        # For a registered-but-unstyled edge type, surface the registry
        # description (EdgeTypeSpec.description) so its meaning is not left
        # implicit behind a bare quoted type name (WI-dazob).
        # Friendly-labelled and unrecognized types are skipped.
        if etype not in _EXPLAIN_EDGE_LABELS:
            from .edge_types import find_edge_type

            spec = find_edge_type(etype)
            if spec is not None:
                print(f"    ({spec.description})")
        for item in group:
            print(f"    - {item[1]} ({item[2]}:{item[3]})")
            if show_provenance:
                _print_edge_provenance(item[7], nodes_by_id)


def _print_edge_provenance(
    edge_dict: Dict[str, Any],
    nodes_by_id: Dict[str, Dict[str, Any]],
) -> None:
    """Print derivation chain details for an edge (--provenance mode)."""
    derived_from = edge_dict.get("derived_from")
    if derived_from == []:
        # An EMPTY list is a linker's positive statement (INV-rukor) that it
        # read no existing graph record — a file-scan pass that minted both
        # ends. ``None`` below is the absence of any statement; folding the two
        # would tell the reader an analyzer made this edge.
        print(
            "      (this pass consumed no existing graph record — it built the "
            "edge from its own source scan)"
        )
        return
    if not derived_from:
        # --provenance must have a VISIBLE effect even on edges with no
        # derivation chain; otherwise `explain --provenance` would match the
        # no-flag form for the analyzer-produced edges that dominate most
        # symbols (INV-rarol). derived_from is recorded on linker-inferred
        # edges (and a C++ call made through a function template); say so. Extending it to every edge is
        # deferred (declared-fields:F5).
        print("      (no derivation chain — analyzer-produced edge)")
        return
    # An endpoints-only value is not a derivation chain (WI-latup). Most
    # edges carrying ``derived_from`` (containment-linker's above all) hold
    # EXACTLY the edge's own ``[src, dst]``. Printing those as "Derived from:
    # <src>, <dst>" would read as a recorded derivation while edges carrying
    # nothing get the honest "(no derivation chain)" — the uninformative rows
    # would look documented. Restating the endpoints tells a reader nothing
    # the edge did not already give them.
    #
    # Kept DISTINCT from the no-value case above rather than folded into it: a
    # linker did run here and did record something, and collapsing the two would
    # hide that. A subset of the endpoints (the inheritance linker passes a
    # one-element list holding the edge's own source) carries no more than the
    # pair, so the test is ``issubset``, not equality.
    #
    # Every linker site whose value restates only its endpoints DECLARES why
    # in the source (enforced by test_edge_derived_from.py, INV-rukor) — honest
    # (a containment edge is decided by parent and child alone), or a known
    # gap marked ``incomplete``. The reader still sees only the value, so the
    # message says what was recorded, not that nothing else existed.
    endpoints = {edge_dict.get("src"), edge_dict.get("dst")}
    if set(derived_from) <= endpoints:
        print(
            "      (derivation chain names only this edge's own endpoints — "
            "no consumed input beyond them was recorded)"
        )
        return
    resolved = []
    for sym_id in derived_from:
        node = nodes_by_id.get(sym_id)
        if node:
            resolved.append(f"{node.get('name', sym_id)} ({node.get('kind', '?')})")
        else:
            resolved.append(sym_id)
    print(f"      Derived from: {', '.join(resolved)}")


@_restores_declaration
def cmd_explain(args: argparse.Namespace) -> int:
    """Explain a symbol with its callers and callees."""
    repo_root = Path(args.path).resolve()

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges = behavior_map.get("edges", [])

    # Field-presence guard (WI-dazob). A substrate emitted by a different schema
    # version may legitimately lack consumer fields (supply_chain, origin,
    # docstring) that this renderer reads — which otherwise looks identical to a
    # symbol for which the field is genuinely inapplicable. Signal the schema
    # drift once so a consumer diffing explain output can tell "code changed"
    # from "substrate schema changed". Gated on the version (not per-node
    # absence, which would false-fire on nearly every real symbol).
    from .schema import SCHEMA_VERSION

    substrate_version = behavior_map.get("schema_version")
    if substrate_version is not None and substrate_version != SCHEMA_VERSION:
        print(
            f"Warning: substrate schema_version {substrate_version!r} differs "
            f"from this build's {SCHEMA_VERSION!r}; consumer fields "
            f"(supply_chain, origin, docstring) may be absent due to schema "
            f"drift rather than genuine inapplicability.",
            file=sys.stderr,
        )

    # Build lookup tables
    nodes_by_id = {n["id"]: n for n in nodes}

    # Compute in-degree for sorting callers/callees by importance
    in_degree: dict[str, int] = {n["id"]: 0 for n in nodes}
    for edge in edges:
        dst = edge.get("dst", "")
        if dst in in_degree:
            in_degree[dst] += 1

    # Get flags
    exclude_tests = getattr(args, "exclude_tests", False)
    with_source = getattr(args, "with_source", False)
    token_budget = getattr(args, "tokens", None)
    show_provenance = getattr(args, "provenance", False)
    # Disambiguation / bounding flags (parity with `symbols`; WI-nanut).
    language_filter = getattr(args, "language", None)
    file_filter = getattr(args, "file", None)
    first_only = getattr(args, "first", False)
    section_limit = getattr(args, "limit", None)

    # Restrict the *matching* pool (not the graph) by language/file so
    # a spec that would be ambiguous across the whole map can be pinned to one
    # symbol. The full `nodes`/`nodes_by_id`/`in_degree` still back the
    # caller/callee display — filtering the match pool, like find_entry_nodes.
    match_pool = nodes
    if language_filter:
        match_pool = [
            n for n in match_pool if n.get("language") == language_filter
        ]
    if file_filter:
        match_pool = [
            n for n in match_pool
            if n.get("path", "").endswith(file_filter)
            or n.get("path", "").endswith("/" + file_filter)
        ]

    # Find matching symbols using priority-based matching (same rules as
    # slice --entry for consistency — WI-gipop).
    # Priority: exact ID → exact path → path suffix → exact name → qualified
    # name → partial name
    spec = args.symbol
    matches = [n for n in match_pool if n.get("id") == spec]
    if not matches:
        matches = [n for n in match_pool if n.get("path") == spec]
    if not matches and ("/" in spec or "\\" in spec):
        matches = [
            n for n in match_pool
            if n.get("path", "").endswith(spec)
            or n.get("path", "").endswith("/" + spec)
        ]
    if not matches:
        matches = [n for n in match_pool if n.get("name") == spec]
    if not matches:
        matches = [
            n for n in match_pool if qualified_name_ends_with(n.get("qualified_name"), spec)
        ]
    if not matches:
        # Case-insensitive name match (NOT present in slice's find_entry_nodes;
        # kept here deliberately, WI-dazob).
        pattern = spec.lower()
        matches = [n for n in match_pool if n.get("name", "").lower() == pattern]
    if not matches:
        # Partial name match (contains)
        matches = [n for n in match_pool if spec in n.get("name", "")]

    if not matches:
        print(f"Error: No symbol found matching '{args.symbol}'", file=sys.stderr)
        return 1

    # Enforce the SAME ambiguity policy as `slice` — a name-based spec
    # resolving to symbols in >1 file is ambiguous (INV-nogof). `--first` is
    # the opt-in escape that picks the top match; `--language`/`--file`
    # (applied above) narrow the pool so the spec resolves unambiguously.
    #
    # The shared AmbiguousEntryError offers `--language` ONLY when the
    # language axis actually splits the candidates, because suggesting it to
    # an all-python ambiguity sends the user round a loop (WI-kutam). It
    # does not offer `--file` either, and deliberately: THIS command has that
    # flag and `slice` does not, so naming it in a message the two SHARE would
    # be inapplicable advice one command over. The full node ID is the remedy
    # both can act on, and it is always printed.
    # A boundary placeholder (``external_symbol``) yields to a real
    # definition of the name, as in ``slice --entry`` (prefer_definitions).
    matches = prefer_definitions(matches, kind=lambda n: str(n.get("kind", "")))
    if first_only:
        matches = matches[:1]
    else:
        try:
            raise_if_ambiguous(spec, [Symbol.from_dict(n) for n in matches])
        except AmbiguousEntryError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1

    # --limit caps how many sections print for a non-ambiguous
    # multi-match (same-file duplicate definitions); None shows all.
    display_matches = matches if section_limit is None else matches[:section_limit]

    # What follows quotes the repository: names, whole docstrings and, by
    # default, source. Like a sketch, explain is read by language models, so
    # it opens with the sketch's line saying that quoted text is data, not
    # instructions -- the same constant, once, before the first quoted text.
    from .sketch import QUOTED_TEXT_NOTICE

    print(QUOTED_TEXT_NOTICE)
    print()

    # Agent instruction files (and the files they @-import) are named, never
    # quoted: the sketch's rule, applied to every source dump below.
    from .agent_instructions import find_instruction_files

    instruction_files = find_instruction_files(repo_root)

    def _held_back_reason(file_path: str) -> Optional[str]:
        rel = file_path
        if os.path.isabs(rel):
            rel = os.path.relpath(rel, repo_root)
        held = instruction_files.get(Path(rel).as_posix())
        return None if held is None else held.reason()

    def _quotable_source(file_path: str, start: int, end: int) -> Optional[str]:
        if _held_back_reason(file_path) is not None:
            return None
        return _extract_source_lines(repo_root, file_path, start, end)

    # Display each match
    for i, node in enumerate(display_matches):
        if i > 0:
            print("\n" + "=" * 60 + "\n")

        symbol_id = node.get("id", "")
        name = node.get("name", "")
        kind = node.get("kind", "")
        lang = node.get("language", "")
        path = node.get("path", "")
        span = node.get("span") or {}
        start_line = span.get("start_line", 0)
        end_line = span.get("end_line", 0)

        print(f"{name} ({kind})")
        print(f"  Location: {path}:{start_line}-{end_line}")
        print(f"  Language: {lang}")

        # Surface the captured docstring (the human-written intent) so
        # `explain` reports what a symbol is for (WI-kipod), not only its
        # location, metrics, and call graph. Absent for symbols the
        # analyzer captured no doc comment for.
        docstring = node.get("docstring")
        if docstring and _held_back_reason(path) is None:
            print(f"  Docstring: {docstring}")

        # Show origin passes (PROV wasAttributedTo)
        node_origin = node.get("origin")
        if node_origin:
            if isinstance(node_origin, list):
                print(f"  Origin: {', '.join(node_origin)}")
            else:
                print(f"  Origin: {node_origin}")

        # What an interface definition says of who may call it
        access = (node.get("meta") or {}).get("access_attributes")
        if access:
            print(f"  Access: [{', '.join(access)}]")

        # Show complexity and LOC if available
        complexity = node.get("cyclomatic_complexity")
        loc = node.get("line_span")
        if complexity is not None or loc is not None:
            metrics = []
            if complexity is not None:
                metrics.append(f"complexity: {complexity}")
            if loc is not None:
                metrics.append(f"lines: {loc}")
            print(f"  Metrics: {', '.join(metrics)}")

        # Show supply chain info if available
        supply_chain = node.get("supply_chain", {})
        if supply_chain:
            tier_name = supply_chain.get("tier_name", "")
            reason = supply_chain.get("reason", "")
            if tier_name:
                sc_info = tier_name
                if reason:
                    sc_info += f" ({reason})"
                print(f"  Supply chain: {sc_info}")

        # Track sources shown for deduplication in with_source mode
        sources_shown: set[str] = set()
        tokens_used = 0

        # Defer all source dumps until after the call-graph
        # summaries print so 'Called by' / 'Calls' appear at the top of
        # the output rather than after hundreds of source lines. The
        # queried-symbol source is precomputed here and printed below
        # the two summaries. (WI-dubum)
        queried_symbol_source: Optional[str] = None
        queried_symbol_source_tokens = 0
        if with_source:
            queried_symbol_source = _quotable_source(path, start_line, end_line)
            if queried_symbol_source:
                queried_symbol_source_tokens = _estimate_tokens(queried_symbol_source)
                # Queried symbol is always shown; reserve its tokens.
                tokens_used += queried_symbol_source_tokens
                sources_shown.add(symbol_id)

        # Find callers (edges where dst = this symbol)
        # Tuple: (in_degree, name, path, line, src_id, src_node, edge_type, edge_dict)
        callers: list[tuple[int, str, str, int, str, Optional[Dict[str, Any]], str, Dict[str, Any]]] = []
        for edge in edges:
            if edge.get("dst") == symbol_id:
                src_id = edge.get("src", "")
                src_node = nodes_by_id.get(src_id)
                src_name = _format_symbol_display_name(src_node, src_id)
                # Extract path from node, or fall back to parsing the symbol ID
                src_path = (
                    src_node.get("path", "")
                    if src_node
                    else _extract_path_from_symbol_id(src_id)
                )
                # Skip test files if --exclude-tests
                if exclude_tests and _is_test_node(src_path, src_node.get("meta") if src_node else None):
                    continue
                src_line = edge.get("line", 0)
                src_in_degree = in_degree.get(src_id, 0)
                edge_type = edge.get("type", "")
                callers.append((src_in_degree, src_name, src_path, src_line, src_id, src_node, edge_type, edge))

        # Sort callers by in-degree (descending), then by name for stability
        callers.sort(key=lambda x: (-x[0], x[1]))

        # Find callees (edges where src = this symbol)
        # Tuple: (in_degree, name, path, line, dst_id, dst_node, edge_type, edge_dict)
        callees: list[tuple[int, str, str, int, str, Optional[Dict[str, Any]], str, Dict[str, Any]]] = []
        for edge in edges:
            if edge.get("src") == symbol_id:
                dst_id = edge.get("dst", "")
                dst_node = nodes_by_id.get(dst_id)
                dst_name = _format_symbol_display_name(dst_node, dst_id)
                # Extract path from node, or fall back to parsing the symbol ID
                dst_path = (
                    dst_node.get("path", "")
                    if dst_node
                    else _extract_path_from_symbol_id(dst_id)
                )
                # Skip test files if --exclude-tests
                if exclude_tests and _is_test_node(dst_path, dst_node.get("meta") if dst_node else None):
                    continue
                edge_line = edge.get("line", 0)
                dst_in_degree = in_degree.get(dst_id, 0)
                edge_type = edge.get("type", "")
                callees.append((dst_in_degree, dst_name, dst_path, edge_line, dst_id, dst_node, edge_type, edge))

        # Sort callees by in-degree (descending), then by name for stability
        callees.sort(key=lambda x: (-x[0], x[1]))

        # In with_source mode, prepare all source items first for budget calculation
        # Each item: (in_degree, symbol_id, display_name, path, start, end, is_module_level, source, tokens)
        caller_source_items: list[tuple[int, str, str, str, int, int, bool, str, int]] = []
        callee_source_items: list[tuple[int, str, str, str, int, int, bool, str, int]] = []

        if with_source:
            # Track IDs added to caller list for deduplication
            caller_ids_added: set[str] = set()

            # Prepare caller source items
            for caller_in_degree, caller_name, caller_path, caller_line, caller_id, caller_node, _et, _ed in callers:
                if caller_id in sources_shown:
                    continue
                is_module_level = (
                    caller_node is not None and caller_node.get("kind") == "file"
                ) or caller_id.endswith(":file:file")

                if is_module_level:
                    start, end = caller_line, caller_line
                elif caller_node:
                    caller_span = caller_node.get("span") or {}
                    start = caller_span.get("start_line", 0)
                    end = caller_span.get("end_line", 0)
                    if not (start and end):  # pragma: no cover
                        continue
                else:  # pragma: no cover
                    continue

                source = _quotable_source(caller_path, start, end)
                if source:
                    tokens = _estimate_tokens(source)
                    caller_source_items.append((
                        caller_in_degree, caller_id, caller_name, caller_path,
                        start, end, is_module_level, source, tokens
                    ))
                    caller_ids_added.add(caller_id)

            # Prepare callee source items (skip if already in caller list)
            for callee_in_degree, callee_name, callee_path, callee_line, callee_id, callee_node, _et, _ed in callees:
                if callee_id in sources_shown or callee_id in caller_ids_added:
                    continue
                is_module_level = (
                    callee_node is not None and callee_node.get("kind") == "file"
                ) or callee_id.endswith(":file:file")

                if is_module_level:
                    start, end = callee_line, callee_line
                elif callee_node:
                    callee_span = callee_node.get("span") or {}
                    start = callee_span.get("start_line", 0)
                    end = callee_span.get("end_line", 0)
                    if not (start and end):  # pragma: no cover
                        continue
                else:  # pragma: no cover
                    continue

                source = _quotable_source(callee_path, start, end)
                if source:
                    tokens = _estimate_tokens(source)
                    callee_source_items.append((
                        callee_in_degree, callee_id, callee_name, callee_path,
                        start, end, is_module_level, source, tokens
                    ))

            # Determine which items to show based on budget
            # Omission order: module-level first, then ascending in-degree (least important first)
            all_items = caller_source_items + callee_source_items
            items_to_show: set[str] = set()  # symbol IDs to show

            if token_budget is None:
                # No budget - show all
                items_to_show = {item[1] for item in all_items}
            else:
                remaining_budget = token_budget - tokens_used
                total_tokens = sum(item[8] for item in all_items)

                if total_tokens <= remaining_budget:
                    # All fit - show all
                    items_to_show = {item[1] for item in all_items}
                else:
                    # Need to omit some. Start with all items, then omit one at a time
                    # in omission order until we fit in budget.
                    # Omission order: module-level first, then ascending in-degree
                    items_to_show = {item[1] for item in all_items}
                    current_total = total_tokens

                    sorted_for_omission = sorted(
                        all_items,
                        key=lambda x: (not x[6], x[0])  # module-level first, then in-degree asc
                    )

                    for item in sorted_for_omission:
                        if current_total <= remaining_budget:
                            break
                        # Omit this item
                        items_to_show.discard(item[1])
                        current_total -= item[8]

        # Print both summaries before any source dumps so the call-graph
        # signal isn't buried beneath hundreds of lines of source code.
        # Display incoming/outgoing summaries, partitioned by edge type so each
        # section label matches its entries' relationship (INV-rarol).
        print()
        _render_explain_edge_sections(
            callers, "in", "Called by", show_provenance, nodes_by_id)
        print()
        _render_explain_edge_sections(
            callees, "out", "Calls", show_provenance, nodes_by_id)

        # Now print all source dumps (queried symbol → callers → callees)
        # after both summaries.
        if with_source:
            held_reason = _held_back_reason(path)
            if held_reason is not None:
                print(
                    f"\n  [Source held back: {path} is an agent instruction file "
                    f"({held_reason})]"
                )
            elif queried_symbol_source:
                print(f"\n  Source ({path}:{start_line}-{end_line}):")
                for line in queried_symbol_source.splitlines():
                    print(f"    {line}")
            else:
                print(f"\n  [Source unavailable: {path}]")

        # Show caller sources (after both summaries)
        if with_source and caller_source_items:
            caller_module_omitted = 0
            caller_regular_omitted = 0
            for _item_in_degree, item_id, item_name, item_path, item_start, item_end, is_mod, source, _ in caller_source_items:
                if item_id not in items_to_show:
                    if is_mod:
                        caller_module_omitted += 1
                    else:
                        caller_regular_omitted += 1
                    continue

                loc_str = f"{item_path}:{item_start}" if item_start == item_end else f"{item_path}:{item_start}-{item_end}"
                label = "(module level) " if is_mod else ""
                print(f"\n  Source for {item_name} {label}({loc_str}):")
                for line in source.splitlines():
                    print(f"    {line}")
                sources_shown.add(item_id)

            if caller_module_omitted > 0:
                print(f"\n  [{caller_module_omitted} module-level call(s) omitted for brevity]")
            if caller_regular_omitted > 0:
                print(f"\n  [{caller_regular_omitted} caller source(s) omitted for brevity]")

        # Show callee sources (after Calls list)
        if with_source and callee_source_items:
            callee_module_omitted = 0
            callee_regular_omitted = 0
            for _item_in_degree, item_id, item_name, item_path, item_start, item_end, is_mod, source, _ in callee_source_items:
                if item_id not in items_to_show:
                    if is_mod:
                        callee_module_omitted += 1
                    else:
                        callee_regular_omitted += 1
                    continue

                loc_str = f"{item_path}:{item_start}" if item_start == item_end else f"{item_path}:{item_start}-{item_end}"
                label = "(module level) " if is_mod else ""
                print(f"\n  Source for {item_name} {label}({loc_str}):")
                for line in source.splitlines():
                    print(f"    {line}")
                sources_shown.add(item_id)

            if callee_module_omitted > 0:
                print(f"\n  [{callee_module_omitted} module-level call(s) omitted for brevity]")
            if callee_regular_omitted > 0:
                print(f"\n  [{callee_regular_omitted} callee source(s) omitted for brevity]")

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "explain", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
    )
    return 0


def _is_large_directory(path: Path, max_entries: int = 200) -> bool:
    """Check if a directory has too many entries for quick scanning.

    Returns True if the directory has more than max_entries immediate children
    (files + directories). This is a heuristic to avoid scanning $HOME or
    other very large directories.
    """
    try:
        count = 0
        for _ in path.iterdir():
            count += 1
            if count > max_entries:
                return True
        return False
    except (PermissionError, OSError):  # pragma: no cover
        return True  # Treat permission errors as "large" to skip scanning


def cmd_catalog(args: argparse.Namespace) -> int:
    """Display available passes and framework patterns.

    Shows:
    1. Suggested passes based on current repo (if any source files found)
    2. All available passes (core and extra)
    3. Available framework YAML patterns (v1.1.x)
    4. A note that packs are deprecated (use --frameworks)
    """
    catalog = get_default_catalog()
    cwd = Path.cwd()
    fmt = getattr(args, "format", "text")

    # Check if this is a very large directory (e.g., $HOME) to avoid slow scans
    detected_languages: set[str] = set()
    large_dir = _is_large_directory(cwd)
    if large_dir:
        if fmt != "json":
            print("Note: Large directory detected - skipping language suggestions.")
            print("      Run from a specific project directory for suggestions.")
            print()
    else:
        # Detect repo profile using existing language detection, without a LOC
        # count - catalog is just for quick hints, not accurate analysis
        profile = detect_profile(cwd)
        detected_languages = set(profile.languages.keys())

    # Show suggested passes based on detected languages
    suggested = suggest_passes_for_languages(detected_languages)

    if fmt == "json":
        frameworks_dir = get_frameworks_dir()
        framework_patterns = (
            [
                {"name": f.stem, "path": str(f)}
                for f in sorted(frameworks_dir.glob("*.yaml"))
            ]
            if frameworks_dir.exists()
            else []
        )
        print(json.dumps(add_schema_envelope(
            {
                "passes": [
                    {
                        "id": p.id,
                        "availability": p.availability,
                        "description": p.description,
                        "available": is_available(p),
                    }
                    for p in catalog.passes
                ],
                "framework_patterns": framework_patterns,
                "suggested": [p.id for p in suggested],
                "large_directory": large_dir,
            },
            view="catalog", schema_version=READ_VIEW_SCHEMA_VERSION,
        ), indent=2))
        return 0

    if suggested:
        print("Suggested for current repo:")
        for p in suggested:
            avail = is_available(p)
            status = "" if avail else " [not installed]"
            print(f"  - {p.id}: {p.description}{status}")
        print()

    # Show all passes
    print("Available Passes:")
    for p in catalog.passes:
        avail = is_available(p)
        status = "" if avail else " [not installed]"
        if p.availability == "core":
            print(f"  - {p.id} (core): {p.description}{status}")
        else:
            print(f"  - {p.id} (extra): {p.description}{status}")

    # Show available framework YAML patterns (v1.1.x)
    print()
    print("Available Framework Patterns (v1.1.x):")
    print("  Use --frameworks to specify which patterns to apply.")
    frameworks_dir = get_frameworks_dir()
    if frameworks_dir.exists():
        yaml_files = sorted(frameworks_dir.glob("*.yaml"))
        for yaml_file in yaml_files:
            name = yaml_file.stem
            print(f"  - {name}")
    else:  # pragma: no cover - frameworks dir always exists in installed package
        print("  (No framework patterns found)")

    # Tell the reader packs are deprecated.
    print()
    print("Note: Packs are deprecated. Use --frameworks instead for semantic")
    print("      detection of routes, controllers, tasks, etc.")

    # Output summary (always at the end)
    _print_output_summary("catalog", stdout_output=True)
    return 0


def cmd_build_grammars(args: argparse.Namespace) -> int:
    """Build tree-sitter grammars from source (Lean, Wolfram, Circom)."""
    if args.check:
        # Just check availability
        status = check_grammar_availability()
        all_available = all(status.values())

        print("Grammar availability:")
        for name, available in status.items():
            symbol = "✓" if available else "✗"
            print(f"  {symbol} tree-sitter-{name}")

        if not all_available:
            print("\nRun 'hypergumbo build-grammars' to build missing grammars.")
            return 1
        return 0

    # Build grammars
    results = build_all_grammars(quiet=args.quiet)

    if all(results.values()):
        return 0
    else:
        failed = [name for name, ok in results.items() if not ok]
        print(f"\nFailed to build: {', '.join(failed)}", file=sys.stderr)
        return 1


def cmd_install_gitleaks(args: argparse.Namespace) -> int:
    """Install gitleaks for secret scanning."""
    if args.check:
        # Just check availability
        available = is_gitleaks_available()
        symbol = "\u2713" if available else "\u2717"
        print(f"gitleaks: {symbol} {'installed' if available else 'not installed'}")

        if not available:
            print("\nRun 'hypergumbo install-gitleaks' to install.")
            return 1
        return 0

    # Install gitleaks
    success = install_gitleaks(quiet=args.quiet)
    return 0 if success else 1


def cmd_uninstall_gitleaks(args: argparse.Namespace) -> int:
    """Uninstall gitleaks secret scanner."""
    success = uninstall_gitleaks(quiet=args.quiet)
    return 0 if success else 1


BACKEND_CHOICES: tuple[str, ...] = (
    "tree-sitter", "rust-analyzer", "scip-python", "scip-typescript", "scip-java",
)
"""The values ``--backend`` accepts: the root parser's ``choices=`` and the
pre-scan's validation read this one tuple, so they cannot drift apart."""


def _strip_backend_flag(
    argv: list[str], parser: argparse.ArgumentParser,
) -> tuple[list[str], list[str]]:
    """Remove every ``--backend X`` / ``--backend=X`` from argv, wherever it sits.

    ``--backend`` is registered on the root parser only, so argparse rejects
    it after the subcommand. ``main`` strips it here instead, which means
    argparse never sees the flag and none of its checks run. This function
    therefore enforces them itself, with argparse's wording, through
    ``parser.error`` (exit 2):

    * a missing value (``--backend`` as the last token, or followed by
      another option) is "expected one argument";
    * a value outside ``BACKEND_CHOICES`` is "invalid choice".

    The flag may be given more than once, one backend each: a repository with
    Rust and Java needs an answer for both. ``tree-sitter`` means none of
    them, so naming another beside it is an error.

    Every token is examined, the last one included: the ``=`` form carries
    its own value. The scan stops at ``--``, after which argparse reads
    every token as a positional. Returns the remaining argv and the choices
    in the order given, each once.
    """
    rest: list[str] = []
    choices: list[str] = []
    idx = 0
    while idx < len(argv) and argv[idx] != "--":
        token = argv[idx]
        idx += 1
        if token == "--backend":
            value = argv[idx] if idx < len(argv) else None
            if value is None or value.startswith("-"):
                parser.error("argument --backend: expected one argument")
            idx += 1
        elif token.startswith("--backend="):
            value = token.split("=", 1)[1]
        else:
            rest.append(token)
            continue
        if value not in BACKEND_CHOICES:
            parser.error(
                f"argument --backend: invalid choice: {value!r} (choose from "
                f"{', '.join(BACKEND_CHOICES)})"
            )
        if value not in choices:
            choices.append(value)
    if "tree-sitter" in choices and len(choices) > 1:
        parser.error("argument --backend: tree-sitter means no other backend, "
                     "so it cannot be given with one")
    return rest + argv[idx:], choices


def _apply_backend_choice(choice: str, repo_root: "Path | None" = None) -> None:
    """Resolve ``--backend <choice>`` and record it for the backend gate.

    ADR-0045 ruling 4. Two things this function is careful about:

    * **The negative arm exists.** ``tree-sitter`` writes an explicit OFF, so
      the opt-out the tool advertises in its own warning ("Disable per run:
      --backend tree-sitter") turns off a backend that
      ``HYPERGUMBO_RUST_ANALYZER=1`` turned on. For this backend that is a
      security property, not an ergonomic one: indexing executes the analysed
      repository's ``build.rs`` and proc macros as the invoking user, so a
      user who exported the variable and then deliberately opted out for one
      untrusted repo must not execute its build scripts anyway.

    * **The environment variable is a TRANSPORT, not a second decision.**
      The gate runs deep inside the analyzer registry, so the resolved answer
      travels to it through the variable. That is only sound while the value
      written here comes from a tier that OUTRANKS the variable -- the flag.
      Never write a config-sourced decision here: it would shadow the
      environment it is supposed to lose to.

    An unrecognised choice writes nothing. ``main`` never passes one: its
    pre-scan (``_strip_backend_flag``) rejects it with exit 2 first.

    ``repo_root`` is the run's declared root (``tool_path.analysis_root``):
    the repository holding the directory the command names. ``_main``
    declares it before this runs and ``_dispatch`` hands it here, so the binary check (a
    ``--version`` probe) leaves out a ``PATH`` entry inside that repository,
    as every later probe of the run does; ``None`` for a command that names
    none.
    """
    decision = resolve_rust_analyzer_optin(flag_choice=choice, environ={})
    if decision is True:
        _ensure_backend_or_exit("rust-analyzer", repo_root)
        os.environ[RUST_ANALYZER_ENV_VAR] = "1"
    elif decision is False:
        os.environ[RUST_ANALYZER_ENV_VAR] = "0"
    # The same flag resolves the scip-python backend through its own
    # vocabulary; `tree-sitter` is an explicit OFF for both, `rust-analyzer`
    # says nothing about this one (None → untouched). (WI-nanom)
    from .backend_selection import SCIP_PYTHON_ENV_VAR, resolve_scip_python_optin

    py_decision = resolve_scip_python_optin(flag_choice=choice, environ={})
    if py_decision is True:
        _ensure_backend_or_exit("scip-python", repo_root)
        os.environ[SCIP_PYTHON_ENV_VAR] = "1"
    elif py_decision is False:
        os.environ[SCIP_PYTHON_ENV_VAR] = "0"
    # And the scip-typescript backend, the same way.
    from .backend_selection import SCIP_TYPESCRIPT_ENV_VAR, resolve_scip_typescript_optin

    ts_decision = resolve_scip_typescript_optin(flag_choice=choice, environ={})
    if ts_decision is True:
        _ensure_backend_or_exit("scip-typescript", repo_root)
        os.environ[SCIP_TYPESCRIPT_ENV_VAR] = "1"
    elif ts_decision is False:
        os.environ[SCIP_TYPESCRIPT_ENV_VAR] = "0"
    # And the scip-java backend. Its indexing runs the project's build, so
    # the flag is the per-run form of a trust grant, like rust-analyzer's.
    from .backend_selection import SCIP_JAVA_ENV_VAR, resolve_scip_java_optin

    java_decision = resolve_scip_java_optin(flag_choice=choice, environ={})
    if java_decision is True:
        _ensure_backend_or_exit("scip-java", repo_root)
        os.environ[SCIP_JAVA_ENV_VAR] = "1"
    elif java_decision is False:
        os.environ[SCIP_JAVA_ENV_VAR] = "0"


#: What the built-in analyzer reads in a backend's place.
_BACKEND_LANGUAGES = {
    "scip-python": "Python", "scip-typescript": "TypeScript and JavaScript",
    "scip-java": "Java and Kotlin", "rust-analyzer": "Rust",
}


def _ensure_backend_or_exit(backend: str, repo_root: "Path | None" = None) -> None:
    """Exit 2, saying how to set it up, when ``--backend <backend>`` cannot run.

    Both halves are asked for: the hypergumbo package, and the program
    answering ``--version``. Without this check a missing half would let the
    run finish with the backend silently off, and the user believing it ran
    (WI-jinoh / BUG-06).

    When the only copy of the program found is the analysed repository's, the
    message says where it is and why it is not run
    (``tool_path.found_only_inside``): installing a program the user already
    has is not the remedy.
    """
    from .backend_presence import is_backend_installed
    from .tool_path import found_only_inside

    if is_backend_installed(backend, repo_root=repo_root):
        return
    refused = found_only_inside(backend, repo_root, os.environ)
    if refused is not None:
        remedy = (f"{refused[0].upper()}{refused[1:]}. Put a directory outside the "
                  f"repository that holds {backend} before it on PATH, or run: "
                  f"hypergumbo install-backend {backend}")
    else:
        remedy = f"To set it up:  hypergumbo install-backend {backend}"
    print(
        f"hypergumbo: error: --backend {backend} isn't set up yet.\n\n{remedy}\n\n"
        f"You can also leave out --backend {backend}: hypergumbo then reads "
        f"{_BACKEND_LANGUAGES[backend]} with its built-in analyzer.",
        file=sys.stderr,
    )
    sys.exit(2)


def cmd_backend_agreement(args: argparse.Namespace) -> int:
    """Measure how two backends agree, from one artifact's provenance slot.

    ADR-0057 §5 rules that the built-in arbitration default is incumbent-first
    "until a per-attribute measurement shows otherwise", and §10 that a
    backend may declare itself authoritative for an attribute only by citing
    a committed table. This is the instrument that produces the table
    (``docs/audits/``, ``kind: backend_agreement``): it reads the merge
    pass's own ``attribution`` / ``alternatives`` and the folded edges, so
    the pairing measured is the pairing the pipeline performed. Markdown by
    default (the committed form), ``--format json`` for a machine reader,
    ``--out`` to write a file instead of stdout. Exit 2 when the artifact
    cannot be read; an artifact with one producer per language is a valid
    measurement that says so, exit 0.
    """
    import datetime as _dt

    from .backend_agreement import measure_backend_agreement, render_markdown, to_json

    artifact_path = Path(args.artifact)
    try:
        artifact = json.loads(artifact_path.read_text())
    except (OSError, ValueError) as exc:
        print(f"hypergumbo backend-agreement: cannot read {artifact_path}: {exc}", file=sys.stderr)
        return 2
    reports = measure_backend_agreement(artifact)
    label = artifact_path.name
    if args.format == "json":
        text = json.dumps(to_json(reports, artifact_label=label), indent=2) + "\n"
    else:
        text = render_markdown(
            reports, artifact_label=label, date=_dt.date.today().isoformat(),
        )
    if args.out:
        _write_out_file(Path(args.out), text)
    else:
        print(text, end="")
    return 0


def cmd_trust_backend(args: argparse.Namespace) -> int:
    """Record, revoke, or show a per-repository backend trust decision.

    ADR-0045 rulings 6-8. This is the durable per-repository opt-in that
    ``HYPERGUMBO_RUST_ANALYZER=1`` in a shell profile could only fake at the
    wrong scope: the variable is global, so it opts in every Rust repository
    the user ever analyses, including ones cloned to audit (WI-sobig).

    HONEST LIMIT ON RULING 6. The ADR asks for a store the human owns and an
    automated agent cannot write, generalising ADR-0013's ``config.yaml``
    ownership pattern. That separation is enforceable only by the OPERATING
    SYSTEM, and only when the agent runs as a different user: hypergumbo
    cannot tell an agent from a person when both share a uid. What this
    command does is write ``0600`` and keep the store out of any synced
    directory; an operator who wants the stronger property must ``chown`` the
    store to the human account, exactly as ``tracker init`` does for its
    config. Documented rather than pretended.
    """
    from .backend_trust import manifests_of, read_decision, record_decision, trust_store_root

    repo_root = Path(args.path).resolve()
    backend = args.backend_name
    revoking, advisory = manifests_of(backend)
    revoking_names = ", ".join(revoking)

    if args.show:
        decision = read_decision(repo_root, backend)
        if decision is None:
            print(f"{backend}: no decision recorded for {repo_root}")
            return 0
        if decision.recorded_grant and decision.build_changed:
            # The one case worth spelling out: they DID say yes, and the file
            # that executes has changed since. Reporting a bare "DECLINED"
            # here would be true of the effective answer and misleading about
            # what happened.
            print(f"{backend}: REVOKED for {decision.repo_path}")
            if backend == "scip_java":
                changed = f"A build file ({revoking_names}, anywhere in the tree)"
            else:
                changed = revoking_names if len(revoking) == 1 else f"One of {revoking_names}"
            print(
                f"  {changed} has changed since you granted this. The grant no "
                "longer applies — review the change, then "
                "re-run this command to grant it again.",
            )
            return 0
        state = "GRANTED" if decision.granted else "DECLINED"
        print(f"{backend}: {state} for {decision.repo_path}")
        if decision.advisory_changed:
            print(
                f"  NOTE: {', '.join(advisory)} has changed since this decision was "
                f"recorded. That does not revoke the grant — only {revoking_names} "
                "does. Mentioned so the change is not invisible.",
            )
        return 0

    granted = not args.revoke
    try:
        record_decision(repo_root, backend, granted, environ=None)
    except ValueError as exc:
        print(f"hypergumbo: error: {exc}", file=sys.stderr)
        return 2
    verb = "Granted" if granted else "Declined"
    print(f"{verb} {backend} for {repo_root}")
    print(f"  recorded in {trust_store_root()}")
    if granted:
        what = (
            "its Maven or Gradle build, and every build script and plugin it declares,"
            if backend == "scip_java" else "its build scripts (build.rs) and proc macros"
        )
        print(f"  Indexing this repository will run {what} as you.")
    return 0


def cmd_trust_catalogues(args: argparse.Namespace) -> int:
    """Record, revoke, or show the per-repository in-repo catalogue grant.

    ADR-0061 ruling 4: catalogue data inside the analysed repository (the
    catalogue keys of its ``.hypergumbo.toml``) loads only when the operator
    opts in. This is the per-repository opt-in, keyed by the resolved path and
    kept under ``$XDG_STATE_HOME`` like backend trust; ``--in-repo-catalogues``
    is the per-run one. A refusal is recorded too, so the run stops asking.
    """
    from .in_repo_catalogues import (
        grant_store_root,
        read_in_repo_decision,
        record_in_repo_decision,
    )

    repo_root = Path(args.path).resolve()
    if args.show:
        decision = read_in_repo_decision(repo_root)
        state = {None: "no decision recorded", True: "GRANTED",
                 False: "DECLINED"}[decision]
        print(f"in-repo catalogues: {state} for {repo_root}")
        return 0
    granted = not args.revoke
    record_in_repo_decision(repo_root, granted)
    verb = "Granted" if granted else "Declined"
    print(f"{verb} in-repo catalogue data for {repo_root}")
    print(f"  recorded in {grant_store_root()}")
    if granted:
        print(
            "  Its .hypergumbo.toml catalogue keys now load on every run; each "
            "file is reported in the verdict with its git state.",
        )
    return 0


def cmd_install_rust_analyzer(args: argparse.Namespace) -> int:
    """Install rust-analyzer (WI-dotud) or report availability via ``--check``.

    ``--check`` reports the status of *both* the rustup binary and the
    ``hypergumbo-lang-rust-analyzer`` Python integration package, and the
    bare ``install-rust-analyzer`` invocation refuses to install the binary
    when the integration package is missing \u2014 installing the binary
    alone leaves the SCIP backend a silent no-op. (WI-jinoh / BUG-06)
    """
    from .rust_analyzer_install import (
        install_rust_analyzer,
        is_rust_analyzer_available,
        is_rust_analyzer_integration_installed,
    )

    integration_installed = is_rust_analyzer_integration_installed()

    if args.check:
        available = is_rust_analyzer_available()
        symbol = "\u2713" if available else "\u2717"
        print(
            f"rust-analyzer: {symbol} "
            f"{'installed' if available else 'not installed'}",
        )
        ipkg_symbol = "\u2713" if integration_installed else "\u2717"
        print(
            f"hypergumbo-lang-rust-analyzer: {ipkg_symbol} "
            f"{'installed' if integration_installed else 'not installed'}",
        )
        if not available:
            from .install_steps import rust_analyzer_install_steps

            print(f"\n{rust_analyzer_install_steps()}")
        if not integration_installed:
            print(
                "\nThe SCIP backend also requires the "
                "hypergumbo-lang-rust-analyzer Python integration package, "
                "which this installs too:\n"
                "  hypergumbo install-backend rust-analyzer",
            )
        return 0 if (available and integration_installed) else 1

    if not integration_installed:
        print(
            "hypergumbo: error: cannot enable the SCIP backend \u2014 the "
            "hypergumbo-lang-rust-analyzer Python integration package is "
            "not installed. Installing the rustup binary alone would "
            "leave --backend rust-analyzer as a silent no-op. To install "
            "both:\n"
            "  hypergumbo install-backend rust-analyzer",
            file=sys.stderr,
        )
        return 2

    success = install_rust_analyzer(quiet=args.quiet)
    return 0 if success else 1


def _rust_may_be_set_up(read: "Callable[[], str] | None" = None) -> Optional[bool]:
    """Ask, before anything is downloaded, when Rust would lack a C compiler.

    True: go on. False: skip Rust. None: there is no terminal to ask, and the
    command should stop. Most Rust projects need a C compiler to build, and
    installing one changes the whole system, so hypergumbo shows the command
    (``c_compiler``) and never runs it.
    """
    from .backend_consent import _at_a_terminal
    from .backend_presence import is_backend_installed
    from .c_compiler import advice, has_c_compiler, install_command

    if has_c_compiler() or is_backend_installed("rust-analyzer"):
        return True
    print(f"No C compiler found. Most Rust projects need one to build.\n{advice(install_command())}\n",
          file=sys.stderr)
    if not _at_a_terminal():
        return None
    while True:
        print("Set up Rust?  [y] I've installed it, check again   [N] skip Rust\n> ",
              end="", file=sys.stderr, flush=True)
        line = (read or sys.stdin.readline)()
        if not line:
            return None
        answer = line.strip().lower()
        if answer in ("", "n", "no"):
            return False
        if answer in ("y", "yes"):
            if has_c_compiler():
                return True
            print("Still no C compiler (looked for cc, gcc and clang).", file=sys.stderr)


_RUST_NEEDS_AN_ANSWER = (
    "hypergumbo: error: there is no terminal to ask whether to set up Rust without a C "
    "compiler. Install one first, or leave Rust out{how}."
)


def cmd_install_backend(args: argparse.Namespace) -> int:
    """Install one or more type-checker backends (``backend_install``)."""
    from .backend_install import (
        SIZES_MB, CannotInstall, InstallFailed, install_backend,
    )
    from .backend_presence import is_backend_installed
    from .install_steps import steps_by_hand

    names = list(dict.fromkeys(args.backends))
    if args.check:
        states = {name: is_backend_installed(name) for name in names}
        for name, here in states.items():
            print(f"{name}: " + ("\u2713 installed" if here else "\u2717 not installed"))
        return 0 if all(states.values()) else 1
    if "rust-analyzer" in names:
        go_on = _rust_may_be_set_up()
        if go_on is None:
            print(_RUST_NEEDS_AN_ANSWER.format(how=""), file=sys.stderr)
            return 2
        if not go_on:
            names.remove("rust-analyzer")
            print("rust-analyzer: skipped")

    def say(line: str) -> None:
        if not args.quiet:
            print(f"  {line}")

    exit_code = 0
    for name in names:
        if is_backend_installed(name):
            print(f"{name}: already installed")
            continue
        download, disk = SIZES_MB[name]
        say(f"{name} can download up to about {download} MB and use {disk} MB of disk.")
        try:
            install_backend(name, say)
        except InstallFailed as exc:
            print(f"hypergumbo: error: {name}: {exc}", file=sys.stderr)
            exit_code = 1
        except CannotInstall as exc:
            print(f"hypergumbo: error: {name}: {exc}\n\n{steps_by_hand(name)}", file=sys.stderr)
            exit_code = 1
        else:
            print(f"{name}: installed. {_BACKEND_LANGUAGES[name]} {_backend_from_now_on(name)}")
    return exit_code


def _backend_from_now_on(name: str) -> str:
    """What installing ``name`` changes about later runs."""
    if name in ("rust-analyzer", "scip-java"):
        return "repositories will be analysed with it once you say yes: it runs their code."
    return "will be analysed with it from now on."


def cmd_uninstall_rust_analyzer(args: argparse.Namespace) -> int:
    """Uninstall rust-analyzer via rustup (WI-dotud)."""
    from .rust_analyzer_install import uninstall_rust_analyzer

    success = uninstall_rust_analyzer(quiet=args.quiet)
    return 0 if success else 1


# add-extras / remove-extras umbrella over the per-component paths (grammars,
# gitleaks, embeddings, and the type-checker backends; WI-josif). Each row is
# (component_name, is_available, install_fn, uninstall_fn), and the table is
# the single source of truth.
def _extras_components() -> list[tuple[str, Callable[..., Any], Callable[..., Any], Callable[..., Any]]]:
    """Return the rows the add-extras / remove-extras umbrella iterates over.

    Names are stable identifiers consumed by ``--skip``; their pretty
    display form (used for ``=== Section ===`` headers) is derived via
    ``_pretty_extras_name``.
    """
    # _is_embeddings_available, _install_embeddings_impl, etc. are
    # module-local helpers; reference via sys.modules so test-patches at
    # ``hypergumbo_core.cli.<name>`` apply during table construction.
    import sys
    cli_mod = sys.modules[__name__]

    return [
        (
            "grammars",
            cli_mod._is_grammars_available,
            cli_mod._install_grammars,
            cli_mod._uninstall_grammars,
        ),
        (
            "gitleaks",
            is_gitleaks_available,
            install_gitleaks,
            uninstall_gitleaks,
        ),
        (
            "embeddings",
            cli_mod._embeddings_ready,
            cli_mod._install_embeddings_impl,
            cli_mod._uninstall_embeddings_impl,
        ),
        *(_backend_row(name) for name in _BACKEND_LANGUAGES),
    ]


def _backend_row(name: str) -> tuple[str, Callable[..., Any], Callable[..., Any], Callable[..., Any]]:
    """The extras row of one type-checker backend."""
    from . import backend_install, backend_presence

    def install(quiet: bool = False) -> bool:
        try:
            backend_install.install_backend(name, (lambda _line: None) if quiet else print)
        except backend_install.InstallFailed as exc:
            print(f"Error: {name}: {exc}", file=sys.stderr)
            return False
        return True

    def uninstall(quiet: bool = False) -> bool:
        removed = backend_install.remove_backend(name)
        if not removed and name == "rust-analyzer":
            return uninstall_rust_analyzer(quiet=quiet)
        if not removed and not quiet:
            print(f"{name} was not installed by hypergumbo, so it stays.")
        return True

    return name, lambda: backend_presence.is_backend_installed(name), install, uninstall


def _pretty_extras_name(name: str) -> str:
    """Convert a row name to the display form used in section headers.

    e.g. ``"grammars"`` -> ``"Grammars"``,
         ``"rust-analyzer"`` -> ``"Rust analyzer"``.
    """
    return name.replace("-", " ").capitalize()


def _is_grammars_available() -> bool:
    """All hypergumbo build-from-source grammars present and loadable."""
    return all(check_grammar_availability().values())


def _install_grammars(quiet: bool = False) -> bool:
    """Build all hypergumbo grammars; return True iff every grammar built.

    Per-grammar failure warnings go to stderr even in ``--quiet`` mode so
    partial-build state is observable. Without a C compiler none can be built,
    which is this machine's lack and no failure (``CannotInstall``). It is asked
    after the attempt: on Windows the build finds a compiler PATH does not show.
    """
    from .backend_install import CannotInstall
    from .c_compiler import has_c_compiler

    results = build_all_grammars(quiet=quiet)
    failed = [name for name, ok in results.items() if not ok]
    if failed and not has_c_compiler():
        raise CannotInstall("no C compiler")
    if failed:
        print(
            f"Warning: Failed to build grammars: {', '.join(failed)}",
            file=sys.stderr,
        )
        return False
    return True


def _uninstall_grammars(quiet: bool = False) -> bool:
    """pip uninstall the three source-built tree-sitter grammars.

    Targets the packages produced by ``_install_grammars`` /
    ``build_all_grammars`` (lean, wolfram, circom). Mirrors the
    ``_uninstall_embeddings_impl`` shape for table-row uniformity.
    """
    import subprocess  # nosec B404 — pip uninstall
    import sys

    if not quiet:
        print("Removing source-built grammars...")
    cmd = [sys.executable, "-m", "pip", "uninstall", "-y",
           "tree-sitter-lean", "tree-sitter-wolfram", "tree-sitter-circom"]
    try:
        result = subprocess.run(  # nosec B603  # noqa: S603
            cmd, capture_output=True, timeout=300.0, cwd=neutral_directory(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"Error uninstalling grammars: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:  # pragma: no cover — pip rarely fails
        return False
    if not quiet:
        print("  Done!")
    return True


def _embedding_models_cached() -> bool:
    """Whether every model analysis loads is already in the local HF cache."""
    from .sketch_embeddings import EMBEDDING_MODELS, _hf_model_is_cached

    return all(_hf_model_is_cached(name) for name in EMBEDDING_MODELS)


def _fetch_embedding_models(quiet: bool) -> bool:
    """Download the embedding model weights; the install path's job (INV-gujus).

    Analysis never downloads a model (its loader is cache-only), so installing
    the library is not enough: without the weights every sketch degrades. Run
    in a fresh interpreter, because the library pip just installed may not be
    importable in this one. Returns False, with the reason on stderr, when the
    download fails.
    """
    import subprocess  # nosec B404 — the model download, install path only

    from .sketch_embeddings import fetch_embedding_models

    if _embedding_models_cached():
        return True
    if not quiet:
        print("Downloading the embedding model weights...")
    # The child imports the function by the name this one carries, so the
    # call is a real reference here (the test-only-reachability gate reads
    # it) and a rename cannot leave a stale string behind. Importing
    # sketch_embeddings in this interpreter is safe: it loads
    # sentence_transformers lazily, inside the function.
    cmd = [sys.executable, "-c",
           f"from {fetch_embedding_models.__module__} import "
           f"{fetch_embedding_models.__name__}; "
           f"{fetch_embedding_models.__name__}()"]
    try:
        result = subprocess.run(  # noqa: S603 # nosec B603
            cmd, check=False, timeout=3600.0, cwd=neutral_directory(),
        )
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"Error downloading the embedding models: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:
        print("Error: the embedding model download failed; re-run "
              "'hypergumbo install-embeddings' with network access.", file=sys.stderr)
        return False
    return True


def _install_embeddings_impl(quiet: bool = False) -> bool:
    """Install what install-embeddings installs, with the extras rows' surface.

    ``EMBEDDINGS_REQUIREMENT`` by pip, then the model weights; the same
    (quiet=...) -> bool surface as every other component, so the extras
    table can treat them uniformly.
    """
    # This adapter is here so _extras_components can reference it via
    # module lookup and keep the table declarative.
    import subprocess  # nosec B404 — pip install
    import sys

    if not quiet:
        print("Installing embedding dependencies...")
    cmd = [sys.executable, "-m", "pip", "install", EMBEDDINGS_REQUIREMENT]
    try:
        result = subprocess.run(  # nosec B603  # noqa: S603
            cmd, capture_output=True, timeout=600.0, cwd=neutral_directory(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"Error installing embeddings: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:
        stderr = result.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        print(
            f"Error: pip install for embeddings exited "
            f"{result.returncode}. {stderr.strip()}",
            file=sys.stderr,
        )
        return False
    if not _fetch_embedding_models(quiet):
        return False
    if not quiet:
        print("  Done!")
    return True


def _uninstall_embeddings_impl(quiet: bool = False) -> bool:
    """Thin adapter for the extras table uninstall path."""
    import subprocess  # nosec B404 — pip uninstall
    import sys

    if not quiet:
        print("Removing embedding dependencies...")
    # sentence-transformers only, as uninstall-embeddings: onnxruntime is
    # not this row's to remove (hypergumbo-core never imports it;
    # hypergumbo-tracker's dedup extra does).
    cmd = [sys.executable, "-m", "pip", "uninstall", "-y", "sentence-transformers"]
    try:
        result = subprocess.run(  # nosec B603  # noqa: S603
            cmd, capture_output=True, timeout=300.0, cwd=neutral_directory(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"Error uninstalling embeddings: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:  # pragma: no cover — pip rarely fails
        return False
    if not quiet:
        print("  Done!")
    return True


def _get_cache_base() -> Path:
    """Get the hypergumbo cache base directory.

    Uses the same XDG-compliant path as sketch_embeddings.
    """
    from .sketch_embeddings import _get_xdg_cache_base

    return _get_xdg_cache_base()


def _format_size(size_bytes: int) -> str:
    """Format bytes into human-readable size."""
    for unit in ["B", "KB", "MB", "GB"]:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"  # pragma: no cover - TB-scale caches extremely rare


def _get_dir_size(path: Path) -> int:
    """Get total size of a directory in bytes."""
    total = 0
    try:
        for entry in path.rglob("*"):
            if entry.is_file():
                try:
                    total += entry.stat().st_size
                except (OSError, PermissionError):  # pragma: no cover
                    pass  # pragma: no cover
    except (OSError, PermissionError):  # pragma: no cover
        pass  # pragma: no cover
    return total


_DEFAULT_HONK_GB = 1.0


def _get_honk_threshold_bytes() -> float | None:
    """Cache honk-threshold in bytes (INV-padum lifecycle policy).

    Reads ``HYPERGUMBO_CACHE_HONK_GB``. Default 1.0 GiB.

    Returns:
        Threshold in bytes, or ``None`` when the user has silenced the
        warning (env var ``0``, ``off``, ``none``, ``false``, empty string,
        or a non-positive numeric value).

    Malformed env values fall back to the default with a UserWarning so
    a typo can't crash any CLI surface that calls this on the hot path.
    """
    raw = os.environ.get("HYPERGUMBO_CACHE_HONK_GB")
    if raw is None:
        return _DEFAULT_HONK_GB * (1024 ** 3)
    raw_stripped = raw.strip().lower()
    if raw_stripped in ("", "0", "off", "none", "false"):
        return None
    try:
        value = float(raw_stripped)
    except ValueError:
        import warnings
        warnings.warn(
            f"Invalid HYPERGUMBO_CACHE_HONK_GB={raw!r}; "
            f"falling back to {_DEFAULT_HONK_GB} GB.",
            stacklevel=2,
        )
        return _DEFAULT_HONK_GB * (1024 ** 3)
    if value <= 0:
        return None
    return value * (1024 ** 3)


_DEFAULT_CACHE_MAX_GB = 5.0
_DEFAULT_SOFT_DELETE_SURVEYS_GB = 2.0
_DEFAULT_SOFT_DELETE_SKETCHES_GB = 0.5
_EVICTION_GRACE_SECONDS = 3600.0
_EVICTION_SCRATCH_PREFIX = ".evicting-"
_SOFT_DELETE_SURVEYS_DIR = "soft-deleted-surveys"
_SOFT_DELETE_SKETCHES_DIR = "soft-deleted-sketches"
_ARCHIVE_PARTIAL_SUFFIX = ".partial"

# The one heavy artifact in a cache entry: survey.json is nearly all of an
# entry's bytes. Everything else in the entry (sketch markdown, the
# 4k/16k/64k tier previews, per-route handler slices) is a sliver. That
# asymmetry is why soft-deleted surveys and soft-deleted sketches are separate
# folders with separate caps: keeping every sketch ever evicted costs almost
# nothing, while keeping every survey is the whole disk problem again.
_SURVEY_ARTIFACT_NAMES = frozenset({"survey.json", "survey.json.gz"})


def _env_gb_to_bytes(var: str, default_gb: float) -> float | None:
    """Read a GiB-valued env knob. ``None`` means the user disabled it.

    Shared by the eviction cap and both soft-delete caps so the disable
    spellings (``0`` / ``off`` / ``none`` / ``false`` / empty) and the
    malformed-value behaviour cannot drift apart between them.

    Malformed values fall back to the DEFAULT with a warning rather than to
    "disabled". This runs on the hot path and a typo must not crash a run; of
    the two failure modes, the default's is visible and re-runnable, while
    silently disabling would resume unbounded growth with nobody informed.
    """
    raw = os.environ.get(var)
    if raw is None:
        return default_gb * (1024 ** 3)
    raw_stripped = raw.strip().lower()
    if raw_stripped in ("", "0", "off", "none", "false"):
        return None
    try:
        value = float(raw_stripped)
    except ValueError:
        import warnings
        warnings.warn(
            f"Invalid {var}={raw!r}; falling back to {default_gb} GB.",
            stacklevel=2,
        )
        return default_gb * (1024 ** 3)
    if value <= 0:
        return None
    return value * (1024 ** 3)


def _get_cache_max_bytes() -> float | None:
    """Live-cache cap (WI-sidin). ``HYPERGUMBO_CACHE_MAX_GB``, default 5.0 GiB.

    DELIBERATELY A SEPARATE KNOB FROM ``HYPERGUMBO_CACHE_HONK_GB``, which is the
    *notice* threshold. The two say different things and reading either as the
    other is wrong in both directions: a user who silenced the notice asked for
    quiet, not for their disk to keep filling; a user who disabled eviction
    still deserves to be told the cache is large. One shared variable would
    also let a cosmetic preference authorise deletion.
    """
    return _env_gb_to_bytes("HYPERGUMBO_CACHE_MAX_GB", _DEFAULT_CACHE_MAX_GB)


def _get_soft_delete_caps() -> dict[str, float | None]:
    """Caps for the two soft-delete folders, keyed by folder name."""
    return {
        _SOFT_DELETE_SURVEYS_DIR: _env_gb_to_bytes(
            "HYPERGUMBO_SOFT_DELETE_SURVEYS_GB", _DEFAULT_SOFT_DELETE_SURVEYS_GB
        ),
        _SOFT_DELETE_SKETCHES_DIR: _env_gb_to_bytes(
            "HYPERGUMBO_SOFT_DELETE_SKETCHES_GB",
            _DEFAULT_SOFT_DELETE_SKETCHES_GB,
        ),
    }


def _collect_evictable_entries(
    cache_dir: Path,
) -> tuple[list[dict[str, Any]], list[Path]]:
    """Enumerate whole cache entries, and separately any crash residue.

    Returns ``(entries, residue)`` where each entry row describes one
    ``<repo>/results/<state_hash>/`` directory with ``path``, ``size``,
    ``last_used`` and ``repo``.

    THE LAYOUT CHECK IS THE SAFETY MECHANISM, not a tidiness measure. Automatic
    reclamation is admissible here only because everything the tool writes
    under this root is derived and regenerable — so anything that does NOT
    match the tool's own layout is, by definition, not something this code put
    there and not something it may touch. A directory with no ``results/``
    child, a loose file, another program's folder: all skipped. The two
    soft-delete folders are skipped by the same rule, since neither has a
    ``results/`` child.

    Symlinks are skipped rather than followed. A symlinked state-hash directory
    is the one shape that turns "reclaim a cache entry" into "destroy whatever
    it points at", and it is not ours to reclaim in any case.
    """
    entries: list[dict[str, Any]] = []
    residue: list[Path] = []
    try:
        repo_dirs = sorted(cache_dir.iterdir())
    except OSError:  # pragma: no cover - unreadable cache root
        return entries, residue  # pragma: no cover
    for repo_dir in repo_dirs:
        if repo_dir.is_symlink() or not repo_dir.is_dir():
            continue
        results_dir = repo_dir / "results"
        if results_dir.is_symlink() or not results_dir.is_dir():
            continue
        for state_dir in sorted(results_dir.iterdir()):
            if state_dir.is_symlink() or not state_dir.is_dir():
                continue
            if state_dir.name.startswith(_EVICTION_SCRATCH_PREFIX):
                # Residue from an eviction interrupted after the rename but
                # before the delete. It can never be read as a cache hit (the
                # name matches no state hash), but it must not leak either.
                residue.append(state_dir)
                continue
            size, last_used, files = _entry_contents(state_dir)
            if not files:
                # A folder with no file in it: nothing to reclaim, and not
                # an entry a repository's "newest" may be (WI-dojot).
                continue
            entries.append({
                "path": state_dir,
                "repo": repo_dir.name,
                "size": size,
                "last_used": last_used,
            })
    return entries, residue


def _entry_contents(state_dir: Path) -> tuple[int, float, int]:
    """One entry's size in bytes, when it was last written, and its file count.

    "Last written" is the newest time of anything in the entry, the entry's
    own folder included. The folder's time alone changes only when something
    is added to it or taken from it: a survey written into an analyzer folder
    that already existed left it where it was, hours old (WI-dojot).
    """
    size = 0
    newest = 0.0
    files = 0
    try:
        for path in [state_dir, *state_dir.rglob("*")]:
            try:
                stat = path.lstat()
            except OSError:  # pragma: no cover - raced deletion
                continue  # pragma: no cover
            newest = max(newest, stat.st_mtime)
            if path.is_file() and not path.is_symlink():
                size += stat.st_size
                files += 1
    except OSError:  # pragma: no cover - unreadable entry
        pass  # pragma: no cover
    return size, newest, files


def _cache_entries_of(paths: Iterable[Path], cache_dir: Path) -> set[Path]:
    """The cache entries (``<repo>/results/<state>/``) that hold any of ``paths``."""
    entries: set[Path] = set()
    for path in paths:
        try:
            parts = Path(path).resolve().relative_to(cache_dir.resolve()).parts
        except ValueError:
            continue
        if len(parts) > 3 and parts[1] == "results":
            entries.add(cache_dir / parts[0] / "results" / parts[2])
    return entries


def _archive_entry(entry_path: Path, repo: str, cache_dir: Path) -> bool:
    """Soft-delete one cache entry: zip it into the two folders, then remove it.

    Returns True when this process moved the entry out of the live cache, False
    when a concurrent run got there first.

    WHY SOFT DELETE RATHER THAN ``rm``. The cache lives under the user's
    ``$HOME``, and an automatic irreversible delete there is a different kind
    of act from bounding a cache. Compression makes reversibility nearly free:
    deflate level 6 shrinks a JSON-heavy entry to a small fraction of its size
    in seconds, a cost that sits inside a run that already took minutes.

    WHY TWO FOLDERS. ``survey.json`` is nearly all of an entry; everything
    else — sketch markdown, tier previews, handler slices — is a sliver. Splitting them
    lets sketches, which are cheap and human-readable, be retained far longer
    than the surveys that are the actual disk problem.

    ORDERING IS THE CRASH-SAFETY ARGUMENT. Archives are written to a
    ``.partial`` name and renamed into place BEFORE the original is touched, so
    every interruption point is safe: during zipping, partial archives and an
    intact entry (the partial is overwritten next run); after zipping, complete
    archives and an intact entry (re-evicted next run, archives overwritten);
    after the entry is renamed to the ``.evicting-`` scratch name, residue that
    can never be read as a cache hit and is reclaimed next run. At no point can
    a half-deleted directory sit at its state-hash name and serve a truncated
    survey as a cache hit.

    TWO RUNS AT ONCE (INV-durin). Nothing serialises evictors: two runs that
    finish together over the cap collect the same candidates, and the loser
    meets a path the winner already archived and removed. So each run writes
    its own ``.partial`` (the pid is in the name; one run must never publish
    another's half-written file), and a ``FileNotFoundError`` at the zip or at
    the entry's rename means the other run got there first: this one stops on
    that entry, with nothing to undo, and its stale partial is swept by
    :func:`_prune_soft_deleted`. It returns False so the caller does not report
    the other run's eviction as its own. One at a partial's publication skips
    that archive and still removes the entry.
    """
    stem = f"{repo}__{entry_path.name}"
    files = [f for f in sorted(entry_path.rglob("*")) if f.is_file()]
    groups: dict[str, list[Path]] = {
        _SOFT_DELETE_SURVEYS_DIR: [
            f for f in files if f.name in _SURVEY_ARTIFACT_NAMES
        ],
        _SOFT_DELETE_SKETCHES_DIR: [
            f for f in files if f.name not in _SURVEY_ARTIFACT_NAMES
        ],
    }
    staged: list[tuple[Path, Path]] = []
    for folder, members in groups.items():
        if not members:
            continue
        dest_dir = cache_dir / folder
        cache_mkdir(dest_dir, parents=True, exist_ok=True)
        final = dest_dir / f"{stem}.zip"
        partial = dest_dir / f"{stem}.zip.{os.getpid()}{_ARCHIVE_PARTIAL_SUFFIX}"
        # Through the zone wrapper, never a bare ZipFile here: the discipline
        # gate matches fs-write primitives by NAME, and it is right to — a
        # syntactic check cannot tell a path-backed ZipFile from an in-memory
        # one, and the wrapper is what makes the zone-barrier sanitizer apply.
        try:
            cache_write_zip(partial, entry_path, members, zone_root=cache_dir)
        except FileNotFoundError:
            return False  # a concurrent evictor removed the entry mid-zip
        staged.append((partial, final))
    for partial, final in staged:
        try:
            cache_rename(partial, final, zone_root=cache_dir)
        except FileNotFoundError:
            continue  # our partial was swept as stale by a concurrent run

    scratch = entry_path.parent / (_EVICTION_SCRATCH_PREFIX + entry_path.name)
    if scratch.exists():  # pragma: no cover - prior residue at the same name
        cache_rmtree(scratch, zone_root=cache_dir, missing_ok=True)  # pragma: no cover
    try:
        cache_rename(entry_path, scratch, zone_root=cache_dir)
    except FileNotFoundError:
        return False  # a concurrent evictor already moved it away
    # A peer may sweep our scratch dir as residue while we remove it.
    cache_rmtree(scratch, zone_root=cache_dir, missing_ok=True)
    return True


def _prune_soft_deleted(cache_dir: Path, *, dry_run: bool = False) -> int:
    """Bound each soft-delete folder, oldest archive first. Returns bytes freed.

    THIS IS THE HARD DELETE, and it is the reason soft-delete is a real policy
    rather than a way of deferring the disk problem. An archive that is
    never removed is still growth. What soft-delete buys is a window in which an
    eviction can be undone, not immortality — so each folder has its own cap and
    the oldest archives leave first.

    Stale ``.partial`` files (a run interrupted mid-zip) are removed here too;
    they are incomplete by construction and no consumer can use them.
    """
    caps = _get_soft_delete_caps()
    freed = 0
    for folder, cap in caps.items():
        dest_dir = cache_dir / folder
        if dest_dir.is_symlink() or not dest_dir.is_dir():
            continue
        archives: list[tuple[float, int, Path]] = []
        for item in sorted(dest_dir.iterdir()):
            if item.is_symlink() or not item.is_file():
                continue
            if item.name.endswith(_ARCHIVE_PARTIAL_SUFFIX):
                freed += item.stat().st_size
                if not dry_run:
                    cache_unlink(item, zone_root=cache_dir)
                continue
            if not item.name.endswith(".zip"):
                continue
            stat = item.stat()
            archives.append((stat.st_mtime, stat.st_size, item))
        if cap is None:
            continue
        total = sum(size for _, size, _ in archives)
        archives.sort(key=lambda row: row[0])
        for _mtime, size, path in archives:
            if total <= cap:
                break
            if not dry_run:
                cache_unlink(path, zone_root=cache_dir)
            total -= size
            freed += size
    return freed


def _housekeep_cache(cache_base: Path, keep: Collection[Path] = ()) -> None:
    """End-of-run cache bounding (WI-sidin) and size notice.

    ``keep``: the entries the run has just written, which it never evicts.

    Housekeeping never fails a finished run (INV-durin): by the time this is
    called every artifact is written, so an exception here -- a race with a
    concurrent evictor, a permissions change under ``~/.cache`` -- is reported
    on stderr and the command still exits 0.
    """
    try:
        _maybe_evict_cache(cache_base, keep=keep)
        _maybe_honk_cache(cache_base)
    except Exception as exc:  # best-effort by contract (INV-durin)
        print(f"Warning: cache housekeeping skipped: {exc}", file=sys.stderr)


def _maybe_evict_cache(
    cache_dir: Path,
    *,
    dry_run: bool = False,
    quiet: bool = False,
    keep: Collection[Path] = (),
) -> int:
    """Bound the cache by soft-deleting least-recently-used entries (WI-sidin).

    Returns the number of bytes reclaimed from the LIVE cache (or that would
    be, under ``dry_run``). Evicted entries are not destroyed — they are zipped
    into ``soft-deleted-surveys/`` and ``soft-deleted-sketches/``, which are
    themselves bounded by :func:`_prune_soft_deleted`.

    Why it exists: the state hash is whole-tree, so an actively-edited repo
    misses on nearly every run and mints another entry of hundreds of MB.
    Without eviction nothing removes them, and the size notice alone does not
    bound the cache.

    THREE THINGS IT REFUSES TO DO, each because the cache lives in the user's
    home directory:

    1. **Never the newest entry of a repo.** Eviction may leave the cache OVER
       the cap; it may not leave a repo with nothing. Dropping the warm entry
       to satisfy a byte budget makes the next run slower for no gain, and
       reads as corruption rather than policy.
    2. **Never a recently-written entry.** An entry is as recent as the
       newest thing in it (:func:`_entry_contents`), so a survey being
       written is the last candidate. The grace period is the second line:
       reclaiming a directory another process is mid-write into breaks THAT
       run, far from here. A read does not count: an entry read every day is
       ranked by when it was last written.
    2a. **Never an entry in ``keep``**: the ones the calling run has just
       written, whatever the times say.
    3. **Never anything that is not ours** — see the layout filter in
       :func:`_collect_evictable_entries`.

    And one thing it must always do: SAY WHAT IT MOVED, naming the knob and the
    fact that the data is recoverable. A cache that reclaims silently gets
    blamed for the next unrelated cold run.
    """
    import time

    cap = _get_cache_max_bytes()
    if cap is None:
        return 0
    if not cache_dir.exists():
        return 0

    entries, residue = _collect_evictable_entries(cache_dir)
    total = sum(int(e["size"]) for e in entries)
    total += sum(_get_dir_size(p) for p in residue)

    newest_per_repo: dict[str, float] = {}
    for entry in entries:
        repo = str(entry["repo"])
        stamp = float(entry["last_used"])
        if stamp > newest_per_repo.get(repo, float("-inf")):
            newest_per_repo[repo] = stamp
    now = time.time()
    kept = {Path(p) for p in keep}
    candidates = [
        e for e in entries
        if float(e["last_used"]) != newest_per_repo[str(e["repo"])]
        and (now - float(e["last_used"])) > _EVICTION_GRACE_SECONDS
        and e["path"] not in kept
    ]
    candidates.sort(key=lambda e: float(e["last_used"]))

    reclaimed = 0
    evicted = 0
    # ``gone`` drives the cap check; ``reclaimed`` / ``evicted`` are what THIS
    # run soft-deleted, which is all the summary may claim (INV-durin).
    gone = 0
    # Residue is already-orphaned data that only still occupies disk, so no
    # policy question arises and nothing is worth archiving. It counts toward
    # the cap but not toward the summary: it is hard-deleted, not recoverable,
    # and it may be a peer's in-flight scratch that the peer reports.
    for path in residue:
        size = _get_dir_size(path)
        if not dry_run:
            cache_rmtree(path, zone_root=cache_dir, missing_ok=True)
        gone += size

    for entry in candidates:
        if total - gone <= cap:
            break
        gone += int(entry["size"])
        if not dry_run and not _archive_entry(
            Path(entry["path"]), str(entry["repo"]), cache_dir
        ):
            continue
        reclaimed += int(entry["size"])
        evicted += 1

    hard_freed = _prune_soft_deleted(cache_dir, dry_run=dry_run)

    if reclaimed and not quiet:
        verb = "Would soft-delete" if dry_run else "Soft-deleted"
        cap_gb = cap / (1024 ** 3)
        lines = [
            f"🧹 {verb} {_format_size(reclaimed)} from the hypergumbo cache "
            f"({evicted} stale {'entry' if evicted == 1 else 'entries'}, "
            f"cap {cap_gb:.1f} GB).",
            f"    Recoverable (zipped) under {cache_dir}/"
            f"{_SOFT_DELETE_SURVEYS_DIR}/ and /{_SOFT_DELETE_SKETCHES_DIR}/",
            "    Tune or disable: HYPERGUMBO_CACHE_MAX_GB=<N>   (0 disables)",
        ]
        if hard_freed:
            lines.insert(1, (
                f"    Also removed {_format_size(hard_freed)} of soft-deleted "
                f"archives past their own caps."
            ))
        print("\n".join(lines), file=sys.stderr)
    return reclaimed


def _list_repo_breakdown(cache_dir: Path) -> list[dict[str, Any]]:
    """Per-repo cache breakdown, sorted by size descending.

    Each row carries ``fingerprint`` (top-level subdir name), ``size``
    (bytes), ``entries`` (count of state-hash subdirs under ``results/``),
    and ``last_used`` (mtime of the repo subdir).
    """
    rows: list[dict[str, Any]] = []
    for entry in cache_dir.iterdir():
        if not entry.is_dir():
            continue
        results_dir = entry / "results"
        entry_count = 0
        if results_dir.is_dir():
            entry_count = sum(1 for s in results_dir.iterdir() if s.is_dir())
        size = _get_dir_size(entry)
        try:
            mtime = entry.stat().st_mtime
        except OSError:  # pragma: no cover
            mtime = 0.0  # pragma: no cover
        rows.append({
            "fingerprint": entry.name,
            "size": size,
            "entries": entry_count,
            "last_used": mtime,
        })
    rows.sort(key=lambda r: r["size"], reverse=True)
    return rows


def _maybe_honk_cache(
    cache_dir: Path, total_size: int | None = None
) -> None:
    """Emit the INV-padum cache honk to stderr when threshold exceeded.

    No-op when the user has silenced via ``HYPERGUMBO_CACHE_HONK_GB=0``,
    the cache directory does not exist, or total size is below threshold.
    The honk identifies the top consumer and lists the actionable next
    steps (inspect / prune / configure) so the user can decide whether
    to retain or prune without leaving the terminal.
    """
    threshold = _get_honk_threshold_bytes()
    if threshold is None:
        return
    if not cache_dir.exists():
        return
    if total_size is None:
        total_size = _get_dir_size(cache_dir)
    if total_size < threshold:
        return
    rows = _list_repo_breakdown(cache_dir)
    threshold_gb = threshold / (1024 ** 3)
    lines = [
        f"⚠  HG cache is {_format_size(total_size)} "
        f"(threshold: {threshold_gb:.1f} GB)",
    ]
    if rows:
        top = rows[0]
        lines.append(
            f"    Top consumer: {top['fingerprint']} "
            f"({_format_size(top['size'])}, {top['entries']} entries)"
        )
    lines.append("    Inspect:   hypergumbo cache-status --per-repo")
    lines.append(
        "    Prune:     hypergumbo cache-clear --repo <id> --keep-latest 5"
    )
    lines.append(
        "    Configure: HYPERGUMBO_CACHE_HONK_GB=<N>   (0 silences)"
    )
    print("\n".join(lines), file=sys.stderr)


def cmd_cache_status(args: argparse.Namespace) -> int:
    """Show cache status and statistics.

    Reports:
    - Number of cached repo entries
    - Total cache size
    - Cache location

    With ``--per-repo``, additionally lists each top-level repo
    subdirectory with size, state-entry count, and last-used time so
    the user can identify which repo is consuming the cache.

    In text mode it then previews on stderr, removing nothing, what the next
    run's eviction would soft-delete, and at the end emits the honk-threshold
    warning (INV-padum lifecycle policy) if total cache size exceeds the
    configured threshold. The warning goes to stderr so it stands out from the
    routine stdout report and pipes / redirects cleanly.
    """
    import time

    cache_dir = _get_cache_base()
    per_repo = getattr(args, "per_repo", False)
    fmt = getattr(args, "format", "text")

    if args.quiet:
        return 0

    if not cache_dir.exists():
        if fmt == "json":
            print(json.dumps(add_schema_envelope(
                {
                    "cache_dir": str(cache_dir),
                    "total_entries": 0,
                    "total_size_bytes": 0,
                    "entries": [],
                    "honk_threshold_bytes": _get_honk_threshold_bytes(),
                },
                view="cache_status", schema_version=READ_VIEW_SCHEMA_VERSION,
            ), indent=2))
        else:
            print(f"Cache directory: {cache_dir}")
            print("Status: empty (directory does not exist)")
            print("0 entries, 0 B")
        return 0

    # Count entries and compute size
    entries = [d for d in cache_dir.iterdir() if d.is_dir()]
    entry_count = len(entries)
    total_size = _get_dir_size(cache_dir)

    # Find oldest and newest entries
    if entries:
        mtimes = [(d, d.stat().st_mtime) for d in entries]
        oldest = min(mtimes, key=lambda x: x[1])
        newest = max(mtimes, key=lambda x: x[1])
        now = time.time()
        oldest_age = int((now - oldest[1]) / 86400)  # days
        newest_age = int((now - newest[1]) / 86400)
    else:
        oldest_age = newest_age = 0

    if fmt == "json":
        now = time.time()
        rows = _list_repo_breakdown(cache_dir)
        entries_json = [
            {
                "fingerprint": row["fingerprint"],
                "size_bytes": row["size"],
                "entry_count": row["entries"],
                "age_days": int((now - row["last_used"]) / 86400),
            }
            for row in rows
        ]
        print(json.dumps(add_schema_envelope(
            {
                "cache_dir": str(cache_dir),
                "total_entries": entry_count,
                "total_size_bytes": total_size,
                "entries": entries_json,
                "honk_threshold_bytes": _get_honk_threshold_bytes(),
            },
            view="cache_status", schema_version=READ_VIEW_SCHEMA_VERSION,
        ), indent=2))
        _maybe_honk_cache(cache_dir, total_size=total_size)
        return 0

    print(f"Cache directory: {cache_dir}")
    print(f"Entries: {entry_count}")
    print(f"Total size: {_format_size(total_size)}")
    if entries:
        print(f"Age range: {newest_age}-{oldest_age} days")

    if per_repo:
        rows = _list_repo_breakdown(cache_dir)
        print("")
        print("By repo:")
        if not rows:
            print("  (none)")
        else:
            now = time.time()
            for row in rows:
                age_days = int((now - row["last_used"]) / 86400)
                if age_days <= 0:
                    age_label = "today"
                elif age_days == 1:
                    age_label = "1 day ago"
                else:
                    age_label = f"{age_days} days ago"
                print(
                    f"  {row['fingerprint']:<20} "
                    f"{_format_size(row['size']):>10}   "
                    f"{row['entries']:>3} entries   "
                    f"(last used: {age_label})"
                )

    # PREVIEW ONLY (WI-sidin). cache-status is a report, and a report must not
    # mutate what it reports on — a user running it to decide whether to prune
    # would otherwise find the decision already taken. dry_run shows the set the
    # next real run would reclaim.
    _maybe_evict_cache(cache_dir, dry_run=True)
    _maybe_honk_cache(cache_dir, total_size=total_size)

    return 0


def cmd_cache_clear(args: argparse.Namespace) -> int:
    """Clear the hypergumbo cache.

    Options:
    - --older-than N: Only remove entries older than N days
    - --dry-run: Show what would be deleted without deleting
    - --repo FINGERPRINT: Restrict deletion to one repo's subtree
    - --keep-latest N: Within --repo, keep the N most recently used
      state-hash subdirs under ``results/`` (INV-padum: targeted prune).
    """
    import time

    cache_dir = _get_cache_base()
    repo = getattr(args, "repo", None)
    keep_latest = getattr(args, "keep_latest", None)

    if keep_latest is not None and repo is None:
        print(
            "Error: --keep-latest requires --repo to scope which repo to prune.",
            file=sys.stderr,
        )
        return 2

    if not cache_dir.exists():
        if not args.quiet:
            print(f"Cache directory does not exist: {cache_dir}")
        return 0

    if repo is not None:
        return _cache_clear_repo(args, cache_dir, repo, keep_latest)

    entries = [d for d in cache_dir.iterdir() if d.is_dir()]
    if not entries:
        if not args.quiet:
            print("Cache is already empty.")
        return 0

    # Filter by age if --older-than is specified
    if args.older_than is not None:
        cutoff = time.time() - (args.older_than * 24 * 60 * 60)
        entries = [d for d in entries if d.stat().st_mtime < cutoff]

    if not entries:
        if not args.quiet:
            print(f"No entries older than {args.older_than} days found.")
        return 0

    total_size = sum(_get_dir_size(e) for e in entries)

    if args.dry_run:
        if not args.quiet:
            print(f"Would delete {len(entries)} entries ({_format_size(total_size)})")
            for entry in entries:
                print(f"  {entry.name}")
        return 0

    # Delete entries
    deleted_count = 0
    for entry in entries:
        # A refusal (an entry that is a symlink out of the cache) is skipped
        # like an OSError; it is a RuntimeError, so it needs naming.
        try:
            cache_rmtree(entry, zone_root=cache_dir)
            deleted_count += 1
        except (OSError, SafetyZoneViolation) as e:
            if not args.quiet:
                print(f"Warning: Could not delete {entry}: {e}")

    if not args.quiet:
        print(f"Deleted {deleted_count} entries ({_format_size(total_size)})")

    return 0


def _cache_clear_repo(
    args: argparse.Namespace,
    cache_dir: Path,
    repo: str,
    keep_latest: int | None,
) -> int:
    """Per-repo cache prune helper for ``cache-clear --repo``.

    Two modes:
    - ``keep_latest is None``: delete the entire repo subdir.
    - ``keep_latest is not None``: delete all but the N most recent
      state-hash subdirs under ``<repo>/results/``.

    Either mode honors ``--dry-run`` and ``--quiet``.
    """
    # ``--repo`` names a cache SUBDIRECTORY, never a filesystem path. Refuse
    # anything path-shaped before it reaches ``cache_dir / repo``, because
    # that join silently discards ``cache_dir`` when ``repo`` is absolute and
    # ``..`` traverses out of it — and ``is_dir()`` tests existence rather
    # than containment, so ``cache-clear --repo /path/to/work`` would
    # recursively delete that directory and report it as a routine eviction.
    #
    # This is the usable-error boundary; ``cache_rmtree``'s safety-zone check
    # is the backstop that catches any future caller bypassing this one.
    # Enumerating what is PERMITTED (a single plain component) rather than
    # blocklisting what is dangerous — a blocklist here would need to keep up
    # with every separator and traversal spelling the platform accepts.
    if repo != Path(repo).name or repo in {"", ".", ".."}:
        print(
            f"hypergumbo: --repo takes a cache entry name, not a path: {repo!r}\n"
            f"           run 'hypergumbo cache-status --per-repo' to see the names.",
            file=sys.stderr,
        )
        return 2

    repo_dir = cache_dir / repo
    if not repo_dir.is_dir():
        if not args.quiet:
            print(f"No cache entries for repo {repo}")
        return 0

    if keep_latest is None:
        size = _get_dir_size(repo_dir)
        if args.dry_run:
            if not args.quiet:
                print(
                    f"Would delete repo {repo} ({_format_size(size)})"
                )
            return 0
        cache_rmtree(repo_dir, zone_root=cache_dir)
        if not args.quiet:
            print(f"Deleted repo {repo} ({_format_size(size)})")
        return 0

    results_dir = repo_dir / "results"
    if not results_dir.is_dir():
        if not args.quiet:
            print(f"No results entries for repo {repo}")
        return 0

    state_dirs = [d for d in results_dir.iterdir() if d.is_dir()]
    state_dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    to_keep = state_dirs[:keep_latest]
    to_delete = state_dirs[keep_latest:]
    if not to_delete:
        if not args.quiet:
            print(
                f"Repo {repo} has {len(state_dirs)} entries; "
                f"nothing to prune (keep-latest={keep_latest})."
            )
        return 0

    total_size = sum(_get_dir_size(d) for d in to_delete)

    if args.dry_run:
        if not args.quiet:
            print(
                f"Would delete {len(to_delete)} entries from repo {repo} "
                f"({_format_size(total_size)}); keeping {len(to_keep)}."
            )
            for d in to_delete:
                print(f"  {d.name}")
        return 0

    deleted = 0
    for d in to_delete:
        try:
            cache_rmtree(d, zone_root=cache_dir)
            deleted += 1
        except (OSError, SafetyZoneViolation) as e:
            if not args.quiet:
                print(
                    f"Warning: Could not delete {d}: {e}", file=sys.stderr
                )

    if not args.quiet:
        print(
            f"Deleted {deleted} entries from repo {repo} "
            f"({_format_size(total_size)}); kept {len(to_keep)}."
        )
    return 0


#: The one sentence-transformers requirement. The ``embeddings`` extras of
#: hypergumbo-core and hypergumbo, ``scripts/install-embeddings`` and the I/O
#: allowlist repeat it, and test_embeddings_requirement holds them to this
#: string. The floor is 5.7 because PYSEC-2026-4164 (local model loading
#: bypasses ``trust_remote_code``) is fixed in 5.6.0, and 5.7.0 is the release
#: the embedding models were verified on.
EMBEDDINGS_REQUIREMENT = "sentence-transformers~=5.7"


def _embeddings_version_ok(version: str) -> bool:
    """Does an installed sentence-transformers ``version`` meet the requirement?

    ``~=5.7`` means 5.x at 5.7 or later. Only the leading release numbers are
    read (``5.7.0rc1`` is 5.7), and a version that does not parse fails.
    """
    import re

    floor = tuple(int(p) for p in EMBEDDINGS_REQUIREMENT.split("~=")[1].split("."))
    parts = re.match(r"(\d+)\.(\d+)", version)
    if parts is None:
        return False
    major, minor = int(parts.group(1)), int(parts.group(2))
    return major == floor[0] and (major, minor) >= floor


def _is_embeddings_available() -> bool:
    """Check if sentence-transformers is available."""
    try:
        import sentence_transformers  # noqa: F401

        return True  # pragma: no cover
    except ImportError:  # pragma: no cover
        return False  # pragma: no cover


def _get_embeddings_version() -> str:
    """Get the installed sentence-transformers version."""
    try:
        import sentence_transformers

        return sentence_transformers.__version__  # pragma: no cover
    except (ImportError, AttributeError):  # pragma: no cover
        return "unknown"  # pragma: no cover


def _embeddings_ready() -> bool:
    """The add-extras row's "installed": what ``install-embeddings --check`` passes on.

    Importable, at ``EMBEDDINGS_REQUIREMENT``, and the model weights fetched.
    Importable alone would let add-extras skip an older (e.g. 5.2.2) install
    the requirement exists to move off (PYSEC-2026-4164). Like the rust-analyzer row's
    predicate, this asks for readiness, so ``remove-extras`` skips an install
    this says is not ready.
    """
    return (_is_embeddings_available()
            and _embeddings_version_ok(_get_embeddings_version())
            and _embedding_models_cached())


def cmd_install_embeddings(args: argparse.Namespace) -> int:
    """Install embedding dependencies (sentence-transformers) and the model weights.

    This enables:
    - Semantic code ranking
    - Elevator pitch generation
    - Config extraction with semantic filtering

    Note: This pulls in PyTorch (~2GB download).
    """
    available = _is_embeddings_available()
    version = _get_embeddings_version() if available else ""
    current = available and _embeddings_version_ok(version)

    if args.check:
        # INV-gujus: analysis never downloads a model, so the library without
        # its weights is not a working install and --check must say so.
        weights = current and _embedding_models_cached()
        symbol = "\u2713" if weights else "\u2717"
        status = "installed" if available else "not installed"
        print(f"embeddings: {symbol} {status}")
        if available:
            print(f"  sentence-transformers {version}")
        if not weights:
            if available and not current:
                print(f"  older than the required {EMBEDDINGS_REQUIREMENT}")
            elif current:
                print("  the model weights have not been downloaded")
            print("\nRun 'hypergumbo install-embeddings' to install.")
            return 1
        return 0

    if current:
        if not args.quiet:
            print(f"Embeddings already installed (sentence-transformers {version})")
        # INV-gujus: the library alone is not enough -- analysis never
        # downloads a model, so make sure the weights are here too.
        return 0 if _fetch_embedding_models(args.quiet) else 1
    if available and not args.quiet:
        print(f"sentence-transformers {version} is older than the required "
              f"{EMBEDDINGS_REQUIREMENT}; upgrading.")

    if not args.quiet:
        print("Installing embedding dependencies...")
        print("Note: This pulls in PyTorch (~2GB download)")
        print()

    # Install via pip subprocess
    try:
        cmd = [sys.executable, "-m", "pip", "install", EMBEDDINGS_REQUIREMENT]
        if args.quiet:
            cmd.append("-q")
        result = subprocess.run(cmd, check=False, cwd=neutral_directory())  # noqa: S603 # nosec B603
        if result.returncode != 0:
            print("Error: pip install failed", file=sys.stderr)
            return 1
    except (subprocess.SubprocessError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if not _fetch_embedding_models(args.quiet):
        return 1

    if not args.quiet:
        print()
        print("Embedding features are now available:")
        print("  - hypergumbo sketch --elevator-pitch")
        print("  - Semantic code ranking")
        print("  - Config extraction with semantic filtering")

    return 0


def cmd_uninstall_embeddings(args: argparse.Namespace) -> int:
    """Uninstall embedding dependencies (sentence-transformers)."""
    if not _is_embeddings_available():
        if not args.quiet:
            print("Embeddings not installed. Nothing to do.")
        return 0

    if not args.quiet:
        print("Uninstalling sentence-transformers...")

    try:
        cmd = [sys.executable, "-m", "pip", "uninstall", "-y", "sentence-transformers"]
        if args.quiet:
            cmd.append("-q")
        result = subprocess.run(cmd, check=False, cwd=neutral_directory())  # noqa: S603 # nosec B603
        if result.returncode != 0:
            print("Error: pip uninstall failed", file=sys.stderr)
            return 1
    except (subprocess.SubprocessError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if args.all:
        if not args.quiet:
            print("Removing PyTorch...")
        for pkg in ["torch", "torchvision", "torchaudio"]:
            try:
                subprocess.run(  # noqa: S603 # nosec B603
                    [sys.executable, "-m", "pip", "uninstall", "-y", pkg],
                    capture_output=True,
                    check=False,
                    cwd=neutral_directory(),
                )
            except (subprocess.SubprocessError, OSError):
                pass  # Ignore errors for packages that may not be installed

    if not args.quiet:
        print()
        print("Embeddings uninstalled.")
        print("hypergumbo will continue to work without embedding features.")

    return 0


def _skipped_extras(args: argparse.Namespace) -> set[str]:
    """The component names ``--skip`` lists."""
    return {s.strip() for s in (getattr(args, "skip", None) or "").split(",") if s.strip()}


def cmd_add_extras(args: argparse.Namespace) -> int:
    """Install (or check) every optional extras component in one call.

    Components already installed are passed over. One this machine cannot have
    (``backend_install.CannotInstall``) is skipped, the reason in the summary,
    and is no failure; anything that went wrong is, and the exit code is 1.
    Whether to set up Rust without a C compiler is asked before the first
    download, so nobody finds a question waiting later.

    ``--check`` prints a status table and exits 0 iff every component is
    installed; exit 1 otherwise so scripts can gate on it.

    ``--skip COMPONENT[,COMPONENT...]`` omits the named components from
    both the status table and the install loop.
    """
    from .backend_install import CannotInstall

    skip = _skipped_extras(args)
    outcomes: list[tuple[str, str, str]] = []
    if "rust-analyzer" not in skip and not getattr(args, "check", False):
        go_on = _rust_may_be_set_up()
        if go_on is None:
            print(_RUST_NEEDS_AN_ANSWER.format(how=" with --skip rust-analyzer"), file=sys.stderr)
            return 2
        if not go_on:
            skip.add("rust-analyzer")
            outcomes.append(("skipped", "rust-analyzer", "no C compiler"))

    rows = [row for row in _extras_components() if row[0] not in skip]

    if getattr(args, "check", False):
        all_present = True
        for name, row_available, _install, _uninstall in rows:
            available = row_available()
            symbol = "\u2713" if available else "\u2717"
            print(
                f"{name}: {symbol} "
                f"{'installed' if available else 'not installed'}",
            )
            if not available:
                all_present = False
        return 0 if all_present else 1

    for name, row_available, install, _uninstall in rows:
        if not args.quiet:
            print(f"=== {_pretty_extras_name(name)} ===")
        detail = (
            f"{_BACKEND_LANGUAGES[name]} {_backend_from_now_on(name)}"
            if name in _BACKEND_LANGUAGES else ""
        )
        if row_available():
            outcomes.append(("already here", name, ""))
        else:
            try:
                installed = install(quiet=args.quiet)
            except CannotInstall as exc:
                outcomes.append(("skipped", name, str(exc)))
            else:
                outcomes.append(("installed", name, detail) if installed else ("FAILED", name, "see above"))
        if not args.quiet:
            print()

    if not args.quiet:
        print("=== Summary ===")
        for state, name, detail in outcomes:
            print(f"  {state:<13} {name:<16} {detail}".rstrip())
        if any(state == "skipped" for state, _name, _detail in outcomes):
            print("\nTo add a backend later:  hypergumbo install-backend NAME")
        print("\nRun 'hypergumbo remove-extras' to uninstall.")

    return 1 if any(state == "FAILED" for state, _name, _detail in outcomes) else 0


def cmd_remove_extras(args: argparse.Namespace) -> int:
    """Uninstall every optional extras component in one call.

    The grammars row pip-uninstalls the three source-built tree-sitter
    grammars (lean, wolfram, circom). Re-adding requires git + a C
    compiler again. A backend's program is removed when hypergumbo installed
    it. rust-analyzer's rustup component is removed whenever rustup is on
    PATH, whoever added it; any other program the user installed stays.

    ``--skip COMPONENT[,COMPONENT...]`` omits the named components.
    """
    skip = _skipped_extras(args)
    rows = [row for row in _extras_components() if row[0] not in skip]

    exit_code = 0
    for name, row_available, _install, uninstall in rows:
        if not args.quiet:
            print(f"=== {_pretty_extras_name(name)} ===")
        if not row_available():
            if not args.quiet:
                print(f"{name} not installed. Skipping.")
        elif not uninstall(quiet=args.quiet):
            exit_code = 1
        if not args.quiet:
            print()

    if not args.quiet:
        print("=== Summary ===")
        print("Extras removed. hypergumbo will continue to work with core features.")
        print("Run 'hypergumbo add-extras' to reinstall.")

    return exit_code



# Default minimum widths for the Symbol and File columns in `cmd_symbols`.
# Roughly twice what Rich's auto-fit picks in narrow (~80-col) hosts like
# Google Colab — wide enough to show full identifiers and short paths
# without ellipsis on common-case content.
_SYMBOLS_DEFAULT_SYMBOL_WIDTH = 60
_SYMBOLS_DEFAULT_FILE_WIDTH = 80
_SYMBOLS_MAX_COL_WIDTH = 1000
# Rich's per-column padding (default (0, 1) => 2 chars * 6 columns) plus a
# small safety margin, added to the DATA-DRIVEN content widths of the four
# inner columns (Kind / In / Out / Deg) to force the console wide enough that
# none is squeezed. A fixed overhead would under-budget the numeric columns
# once In/Deg reach 4 digits, and Rich would proportionally squeeze them into
# "10…" — destroying the rank the `symbols` command exists to surface
# (INV-ripoh).
_SYMBOLS_COLUMN_PADDING = 14


def _symbols_column_config(
    *, col_width: int | None, wrap: bool,
) -> tuple[int, int, str, bool]:
    """Resolve Symbol/File column widths and overflow strategy for ``cmd_symbols``.

    Returns ``(symbol_width, file_width, overflow, no_wrap)``:

    - When ``col_width`` is ``None`` the columns use the wider-than-default
      minimums (60/80) so output stays readable in narrow hosts (Colab).
    - When ``col_width`` is set both columns use it, clamped to
      ``[1, _SYMBOLS_MAX_COL_WIDTH]`` (1000-char sanity bound).
    - ``wrap=True`` switches the overflow strategy to ``"fold"`` (mid-token
      wrap) and disables ``no_wrap``; otherwise content is truncated with
      ``"ellipsis"``.
    """
    if col_width is None:
        symbol_w = _SYMBOLS_DEFAULT_SYMBOL_WIDTH
        file_w = _SYMBOLS_DEFAULT_FILE_WIDTH
    else:
        bounded = max(1, min(col_width, _SYMBOLS_MAX_COL_WIDTH))
        symbol_w = bounded
        file_w = bounded
    overflow = "fold" if wrap else "ellipsis"
    no_wrap = not wrap
    return symbol_w, file_w, overflow, no_wrap


def _symbols_population_line(
    nodes: list[dict[str, Any]],
    ranked_rows: list[tuple[str, str, int, int, int, str, str]],
    hidden_by_kind: int,
) -> str:
    """The population ``symbols`` ranks, said under its table (WI-kojof).

    ``sketch`` ranks only key declarations outside tests and ``compact``
    seeds from the same set, while this table ranks every node of the map a
    kind does not hide, external stand-ins included; the three answer
    "which symbols matter" over three populations, so each says which. The
    line is counts, read off the run, so it cannot drift from the filter:
    the nodes ranked (before ``--limit``), how many of them are external
    stand-ins (:func:`ir.is_external_boundary`), the nodes a kind hides by
    default, and the ones the options given (``--kind``, ``--language``,
    ``--exclude-tests``, ``--max-per-file``) left out."""
    ranked_ids = {row[6] for row in ranked_rows}
    external = sum(
        1 for node in nodes if node["id"] in ranked_ids and is_external_boundary(node)
    )
    by_options = len(nodes) - hidden_by_kind - len(ranked_rows)
    return (
        f"Ranked {len(ranked_rows)} of the map's {len(nodes)} nodes, "
        f"{external} of them external stand-ins; {hidden_by_kind} hidden by "
        f"kind (--kind <kind> lists one), {by_options} left out by the options given."
    )


@_restores_declaration
def cmd_symbols(args: argparse.Namespace) -> int:
    """Display symbol catalog with connectivity information.

    Shows a table of symbols in ``ranking.rank_symbols()`` order, edges below
    confidence 0.5 dropped.  Connectors (symbols with both incoming and
    outgoing edges) rank above pure sinks (high in-degree but low out-degree,
    like error sentinels and no-op stubs).

    Base formula: ``in_degree * (1 + ln(1 + out_degree))``, same as
    ``ranking.compute_centrality()``; pure sinks get 0.5x, then the ranking
    module's damping and dampeners apply.  This prevents trivial stubs with
    100+ in-degree from dominating rankings over genuine architectural hubs.

    Uses Rich for auto-adjusting column widths and proper text wrapping.
    """
    repo_root = Path(args.path).resolve()

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges_raw = behavior_map.get("edges", [])

    # Build node ID set and ID->path mapping for filtering
    node_ids = {n["id"] for n in nodes}
    node_paths: dict[str, str] = {n["id"]: n.get("path", "") for n in nodes}
    node_meta: dict[str, Any] = {n["id"]: n.get("meta") for n in nodes}

    # Check exclude_tests flag before computing degrees
    exclude_tests = getattr(args, "exclude_tests", False)

    # Convert to IR objects for rank_symbols()
    ir_symbols = [Symbol.from_dict(n) for n in nodes]
    ir_edges = [Edge.from_dict(e) for e in edges_raw]

    # Get canonical ranking from rank_symbols().
    # min_edge_confidence=0.5 excludes low-confidence edges (unresolved
    # bare calls, 0.40) that inflate in-degree for common method
    # names via name-collision false positives (e.g. .labels(), .rules()).
    ranked = rank_symbols(ir_symbols, ir_edges, min_edge_confidence=0.5)
    rank_by_id: dict[str, int] = {rs.symbol.id: rs.rank for rs in ranked}

    # Minimum edge confidence for degree *display* counts.
    # Low-confidence edges (unresolved bare calls, 0.40) inflate
    # in-degree for common method names like .Lock(), .get(), .setValue().
    _MIN_EDGE_CONFIDENCE = 0.5

    # Compute in-degree and out-degree for display (In/Out/Deg columns).
    # This filtering is for display counts only — sort order comes from
    # rank_symbols() above.
    in_degree: dict[str, int] = {n["id"]: 0 for n in nodes}
    out_degree: dict[str, int] = {n["id"]: 0 for n in nodes}

    for edge in edges_raw:
        src = edge.get("src", "")
        dst = edge.get("dst", "")

        # Filter low-confidence edges to prevent method name collision
        # artifacts (inflated in-degree on common method names)
        if edge.get("confidence", 1.0) < _MIN_EDGE_CONFIDENCE:
            continue

        # If excluding tests, skip edges involving test files.
        # Inheritance edges are always preserved because they reflect
        # architectural importance of the target (base class / interface /
        # mixin), regardless of where the source lives. The family comes
        # from the registry, so Solidity ``inherits`` and Ruby mixin edges
        # count too, not only ``extends`` / ``implements`` (INV-nosoz).
        if exclude_tests:
            if not is_inheritance_edge_record(edge):
                src_path = node_paths.get(src, _extract_path_from_symbol_id(src))
                dst_path = node_paths.get(dst, _extract_path_from_symbol_id(dst))
                if _is_test_node(src_path, node_meta.get(src)) or _is_test_node(dst_path, node_meta.get(dst)):
                    continue

        if src in node_ids:
            out_degree[src] = out_degree.get(src, 0) + 1
        if dst in node_ids:
            in_degree[dst] = in_degree.get(dst, 0) + 1

    # Build list of symbols with their degrees
    # Tuple: (name, kind, in_degree, out_degree, total_degree, path, node_id)
    symbol_rows: list[tuple[str, str, int, int, int, str, str]] = []
    hidden_by_kind = 0

    for node in nodes:
        node_id = node["id"]
        name = _format_symbol_display_name(node, node_id)
        kind = node.get("kind", "")
        path = node.get("path", "")
        lang = node.get("language", "")
        ind = in_degree.get(node_id, 0)
        outd = out_degree.get(node_id, 0)
        degree = ind + outd

        # Apply filters. Dual-shape predicate: a node whose excluded role is
        # carried as meta.framework_role (kind=function|method, the ADR-0027
        # §"Phase 3" framework_role fold) is excluded the same as one whose
        # kind is that role (WI-jukav).
        #
        # The default silent kind-exclusion (file / variable / CSS
        # kinds / npm packages — low-value for a connectivity table) must NOT
        # override an EXPLICIT `--kind file` / `--kind variable`. Suppress the
        # pre-filter only when the user did not ask for this exact kind; the
        # `--kind` mismatch filter below still hides everything else (WI-sufuh).
        if is_excluded_kind(kind, node.get("meta"), language=lang or None) and not (
            args.kind and kind == args.kind
        ):
            hidden_by_kind += 1
            continue
        if args.kind and kind != args.kind:
            continue
        if args.language and lang != args.language:
            continue
        if exclude_tests and _is_test_node(path, node.get("meta")):
            continue

        symbol_rows.append((name, kind, ind, outd, degree, path, node_id))

    # Sort by canonical rank_symbols() position (lower rank = more important)
    symbol_rows.sort(key=lambda r: (rank_by_id.get(r[6], len(nodes)), r[0]))

    # Apply --max-per-file limit if specified
    max_per_file = getattr(args, "max_per_file", None)
    if max_per_file is not None:
        file_counts: dict[str, int] = {}
        filtered_rows: list[tuple[str, str, int, int, int, str, str]] = []
        for row in symbol_rows:
            path = row[5]
            count = file_counts.get(path, 0)
            if count < max_per_file:
                filtered_rows.append(row)
                file_counts[path] = count + 1
        symbol_rows = filtered_rows

    # Output
    total_count = len(symbol_rows)
    limit = args.limit if not args.all else None

    if limit and total_count > limit:
        display_rows = symbol_rows[:limit]
        omitted = total_count - limit
    else:
        display_rows = symbol_rows
        omitted = 0

    if not display_rows:
        print("No symbols found.")
        print(_symbols_population_line(nodes, symbol_rows, hidden_by_kind))
        cached_set = {input_path} if was_cached else set()
        artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
        _print_output_summary(
            "symbols", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
        )
        return 0

    # Resolve Symbol/File column-width controls. Defaults widen the two
    # text columns so narrow hosts (e.g. Google Colab, where Rich detects
    # ~80 cols) don't squeeze them into ellipsized stubs.
    symbol_width, file_width, overflow, no_wrap_flag = _symbols_column_config(
        col_width=getattr(args, "col_width", None),
        wrap=getattr(args, "wrap", False),
    )

    # Force the console width wide enough to fit Symbol + File at their
    # requested widths plus the four narrow inner columns (Kind / In / Out
    # / Deg) and Rich's per-column padding. In a wider terminal we honor
    # that, so the table can grow naturally; in a narrow terminal (Colab,
    # CI logs) the table overflows the viewport — a horizontal scroll is
    # the correct trade-off when the user has explicitly asked for wide
    # columns.
    detected_width = shutil.get_terminal_size(fallback=(120, 24)).columns
    # Data-driven widths for the four inner columns: each must be at least as
    # wide as its widest cell (or its header), so the required console width
    # reflects the actual values and Rich never squeezes a numeric column into
    # an ellipsis (INV-ripoh). Header labels floor the numeric widths.
    kind_width = max((len(r[1]) for r in display_rows), default=4)
    in_width = max([len("In")] + [len(str(r[2])) for r in display_rows])
    out_width = max([len("Out")] + [len(str(r[3])) for r in display_rows])
    deg_width = max([len("Deg")] + [len(str(r[4])) for r in display_rows])
    required_width = (
        symbol_width + file_width
        + kind_width + in_width + out_width + deg_width
        + _SYMBOLS_COLUMN_PADDING
    )
    # PipeConsole, not rich's Console: a reader leaving the pipe is a
    # BrokenPipeError main() answers with 141, not rich's SystemExit(1).
    console = PipeConsole(width=max(detected_width, required_width))
    table = Table(show_header=True, header_style="bold", box=None)

    table.add_column(
        "Symbol", style="cyan",
        width=symbol_width, no_wrap=no_wrap_flag, overflow=overflow,
    )
    table.add_column("Kind", style="green", min_width=kind_width, no_wrap=True)
    table.add_column("In", justify="right", style="yellow",
                     min_width=in_width, no_wrap=True)
    table.add_column("Out", justify="right", style="yellow",
                     min_width=out_width, no_wrap=True)
    table.add_column("Deg", justify="right", style="bold yellow",
                     min_width=deg_width, no_wrap=True)
    table.add_column(
        "File", style="dim",
        width=file_width, no_wrap=no_wrap_flag, overflow=overflow,
    )

    # Add rows
    for name, kind, ind, outd, degree, path, _nid in display_rows:
        table.add_row(name, kind, str(ind), str(outd), str(degree), path)

    console.print(table)

    # Show omitted message
    if omitted > 0:
        console.print(
            f"\n[dim]{omitted} additional symbols omitted for brevity; "
            "run with --all to show them[/dim]"
        )
    console.print(f"[dim]{_symbols_population_line(nodes, symbol_rows, hidden_by_kind)}[/dim]")

    # Output summary
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "symbols", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
    )
    return 0


@_restores_declaration
def cmd_compact(args: argparse.Namespace) -> int:
    """Convert a behavior map to compact form with coverage-based truncation.

    Reads an existing behavior map JSON and outputs a compact version with:
    - A connected core by default; ``--no-connectivity`` takes top symbols
      by centrality coverage
    - Summary of omitted symbols (bag-of-words, path patterns, kinds)
    - Induced subgraph edges (only edges between included symbols)

    This is useful for post-processing large behavior maps into LLM-friendly
    formats without re-running the full analysis.
    """
    # Cross-flag numeric coherence (single-flag ranges are enforced by the
    # argparse type= validators). max < min is a configuration error (WI-vusaf).
    if args.max_symbols < args.min_symbols:
        print(
            f"Error: --max-symbols ({args.max_symbols}) must be >= "
            f"--min-symbols ({args.min_symbols})",
            file=sys.stderr,
        )
        return 2

    input_path = Path(args.input).resolve()

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges_data = behavior_map.get("edges", [])

    # Convert to Symbol and Edge objects for compact module
    symbols = [Symbol.from_dict(n) for n in nodes]
    edges = [Edge.from_dict(e) for e in edges_data]

    # Configure compact mode
    config = CompactConfig(
        target_coverage=args.coverage,
        max_symbols=args.max_symbols,
        min_symbols=args.min_symbols,
        # The symbol budget is filled from one GLOBAL ranking, not
        # per-language floors (WI-kolal, D12). language_proportional floors
        # would (a) break --max-symbols containment monotonicity via
        # non-monotonic remainder redistribution and (b) diverge from a
        # global ordering.
        language_proportional=False,
    )

    # Connectivity-aware "connected core" is the DEFAULT for compact;
    # --no-connectivity opts into centrality-ranked selection (WI-zulij;
    # compact departs from D12's centrality-ranked default here). Compact's
    # output is consumed as a GRAPH (its in-tree diagnostic,
    # hypergumbo_diag.analyze_compact, scores it on connected components), and
    # centrality-ranked crops leave far more isolated nodes, more so as the
    # budget grows. sketch keeps
    # centrality-ranked — it is a reading surface, not a graph.
    connectivity_aware = getattr(args, "connectivity", True)

    # Generate compact behavior map
    compact_map = format_compact_behavior_map(
        behavior_map, symbols, edges, config,
        force_include_entrypoints=True,
        connectivity_aware=connectivity_aware,
    )

    # Output
    out_path = Path(args.out).resolve() if args.out else None

    if out_path:
        user_out_mkdir(out_path.parent, parents=True, exist_ok=True)
        user_out_open_json_dump(out_path, compact_map)
        print(f"Compact behavior map written to: {out_path}")
    else:
        print(json.dumps(compact_map, indent=2, sort_keys=True))

    return 0


def _load_config_or_exit(repo_root: Path) -> "LayeredConfig":
    """Load both config tiers, or exit with the reason.

    A rejected setting must not surface as a traceback: the two cases that
    reach here are a user's typo and a repository trying to grant itself the
    right to execute its own build scripts, and both deserve a sentence the
    reader can act on. Matches the ``_ensure_*_or_exit`` shape already used
    for the parse-time backend gates.
    """
    from .user_config import ConfigError, load_layered_config

    try:
        return load_layered_config(repo_root=repo_root)
    except ConfigError as exc:
        print(f"hypergumbo: error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def _higher_fidelity_backends_available(
    languages: set[str],
    repo_root: "Path | None" = None,
) -> dict[str, str]:
    """Rust, when present here and rust-analyzer is INSTALLED; no other backend is asked.

    Without this, a rust repository analysed with rust-analyzer installed but
    not enabled would produce a verdict indistinguishable from one on a machine
    where no such backend exists, and a reader would act differently on those
    two (WI-lagod). This
    is the "what could have run" half; ``analysis_fidelity`` is the "what ran"
    half, and ``compute_boundary_coverage`` subtracts the second from the first
    so a run that USED the backend is not told to enable it.

    Derived HERE rather than inside ``verify_claims`` on purpose: "is the binary
    on this machine" is a fact about the machine, and that module reasons about
    an edge set. Putting a ``shutil.which`` inside it would make a pure function
    of the graph depend on the host.

    ``repo_root`` reaches the probe, so a ``PATH`` entry inside the analysed
    repository cannot answer for rust-analyzer (both verify-claims paths
    pass it).
    """
    if "rust" not in languages:
        return {}
    if not is_rust_analyzer_available(repo_root=repo_root):
        return {}
    return {"rust": "rust-analyzer"}


def _resolve_io_overlay_layers(
    args: argparse.Namespace,
    claims_paths: "list[Path] | None" = None,
    repo_root: "Path | None" = None,
) -> "tuple[list[tuple[Path, str]], list[tuple[Path, str]]]":
    """``(loaded, omitted)``: the I/O overlay paths beyond the shipped ones, with origins.

    ``loaded`` is in ASCENDING precedence, each path beside its origin --
    ``user_channel`` / ``config`` / ``in_repo_config`` / ``claims_file`` /
    ``cli`` -- which is what lets a verdict name whose file each completeness
    grant came from (ADR-0061 ruling 5). Callers assemble catalogues through
    :func:`_resolve_io_catalogs`, which calls this.

    Mirrors the taint arm's layering (INV-hukug) rather than inventing a
    second rule (INV-fotav): claims-file ``extra_catalogs: io_primitives:``
    entries sit BELOW CLI ``--io-primitives`` flags, and ``load_catalog``
    treats a later path as the winner on qualified-name collision, so the
    concatenation order below IS the precedence order.

    ADR-0047 ruling 3 adds the user's ``io_primitives.d/`` BENEATH EVERYTHING
    (WI-talaz). It is scanned, not named, which makes it the least specific
    statement of intent a user can make, so an explicitly-named path in
    ``config.toml`` wins over a file dropped in the directory.

    ADR-0045 ruling 4 adds the two config tiers BENEATH the claims file, in
    the order the ruling fixes -- user config, then project config, then the
    claims file, then the flag. The project tier (``.hypergumbo.toml``) loads
    only on opt-in (``--in-repo-catalogues`` or a ``trust-catalogues`` grant;
    see ``_opted_in_repo_overlays``); without one it contributes nothing. A
    setting named closer to this specific invocation wins. ``repo_root`` is
    optional so a caller that has not resolved one simply gets no config tiers
    rather than a crash; that is a real case (analysis from a cached map with
    no repository in hand) and not a defensive branch.

    ``omitted`` is every overlay ``--no-default-overlays`` removed (empty
    without the flag), with its origin. A report on the run needs both halves
    (INV-dozav): describing the loaded files from the RAW flag and claims-file
    lists would name a file the run never read as user-supplied input with a
    withheld grant, while stderr says it was omitted.
    """
    out: "list[tuple[Path, str]]" = [
        (p, "user_channel") for p in user_overlay_paths()
    ]
    if repo_root is not None:
        config = _load_config_or_exit(repo_root)
        out += [(p, "config") for p in config.io_primitives]
        out += [(p, "in_repo_config") for p in _opted_in_repo_overlays(
            args, repo_root, config.in_repo_io_primitives,
        )]
    out += [(Path(p), "claims_file") for p in claims_paths or []]
    out += [
        (Path(p), "cli") for p in (getattr(args, "io_primitives", None) or [])
    ]
    if getattr(args, "no_default_overlays", False):
        return _split_community_overlays(out)
    return out, []


class _ResolvedIoCatalogs(NamedTuple):
    """What :func:`_resolve_io_catalogs` assembled for one run.

    ``catalogs`` is keyed by each requested language AND by the catalogue's
    own language where an alias or parent resolved to another
    (``typescript`` -> ``javascript``), so a lookup by an edge's language
    prefix finds it whichever spelling the edge carries. ``unsupported`` is
    every requested language with no catalogue at all (INV-javam).
    ``loaded`` and ``omitted`` are the overlay files, each with its origin
    (:func:`_resolve_io_overlay_layers`).
    """

    catalogs: Dict[str, Any]
    unsupported: List[str]
    loaded: "list[tuple[Path, str]]"
    omitted: "list[tuple[Path, str]]"


def _resolve_io_catalogs(
    args: argparse.Namespace,
    languages: Iterable[str],
    *,
    repo_root: "Path | None",
    claims_paths: "Sequence[Path]" = (),
    disclose: bool = True,
) -> _ResolvedIoCatalogs:
    """THE ONE place a view assembles its I/O catalogues (WI-tobit).

    io-boundaries, verify-claims, ``slice --io-boundary`` and the self-claims
    coverage guard all call it. A view that ran ``load_catalog`` in a loop of
    its own would drift from the others in which overlays it reads and which
    include rule it applies. One function means one answer to "which rows
    classify this run's calls":

    * the overlays: the user's ``io_primitives.d``, ``config.toml``, an
      opted-in ``.hypergumbo.toml``, the claims file's ``extra_catalogs``
      (``claims_paths``) and ``--io-primitives``, in that ascending
      precedence, minus the community files ``--no-default-overlays`` omits
      (:func:`_resolve_io_overlay_layers`);
    * the shipped community defaults, unless ``--no-default-overlays``;
    * the include rule: a catalogue counts when it is supported and has rows.

    ``args`` is read only through ``getattr``, so a caller with no command
    line (the coverage guard) passes an empty ``argparse.Namespace`` and gets
    the defaults the cron's ``check-self-claims`` run gets.

    ``disclose`` prints the same stderr notices in every command: catalogues
    still in progress, community rows loaded, overlays loaded, and languages
    whose only rows are overlay rows (ADR-0047 ruling 6). A bad overlay
    raises :class:`~.io_boundary.IoPrimitiveOverlayError`; each caller maps
    it to its own exit code.
    """
    from .io_boundary import load_catalog

    wanted = sorted({lang for lang in languages if lang})
    include_defaults = not getattr(args, "no_default_overlays", False)
    if disclose:
        _warn_in_progress_catalogs(wanted)
        if include_defaults:
            _warn_default_overlays(wanted)
    loaded, omitted = _resolve_io_overlay_layers(
        args, list(claims_paths), repo_root,
    )
    overlay_paths = [p for p, _ in loaded]
    if disclose:
        _disclose_io_overlays(overlay_paths)
    catalogs: Dict[str, Any] = {}
    unsupported: List[str] = []
    for lang in wanted:
        catalog = load_catalog(
            lang, overlay_paths=overlay_paths, include_defaults=include_defaults,
        )
        if not catalog.is_supported:
            unsupported.append(lang)
            continue
        if catalog.primitives:
            catalogs[lang] = catalog
            # Also key by the catalog's base language so edge-prefix lookups
            # work when the catalog's base differs from the Symbol's language
            # (catalog aliases like typescript->javascript or groovy->java in
            # io_boundary._CATALOG_ALIASES) -- unless that language was asked
            # for itself, whose own load (which a typescript-only overlay
            # does not reach) keeps the key.
            if catalog.language != lang and catalog.language not in wanted:
                catalogs[catalog.language] = catalog
    if disclose:
        _warn_overlay_only_catalogs(catalogs)
    return _ResolvedIoCatalogs(catalogs, unsupported, loaded, omitted)


def _add_io_catalogue_flags(
    parser: argparse.ArgumentParser, *, no_default_overlays_help: str = "",
) -> None:
    """The three flags :func:`_resolve_io_catalogs` reads, for one subcommand.

    Every command that classifies I/O takes the same three, so a catalogue
    configuration that works on one works on the others.
    ``no_default_overlays_help`` replaces the flag's help where the command
    omits more than the I/O overlays (verify-claims also drops the community
    taint and summary files).
    """
    parser.add_argument(
        "--no-default-overlays",
        action="store_true",
        help=no_default_overlays_help or (
            "Do not load the community I/O overlays that ship with "
            "hypergumbo. They are third-party rows hypergumbo distributes "
            "and discloses but does not vouch for; this omits "
            "them, and any overlay declaring provenance: community, leaving "
            "only the stdlib-scoped built-in catalog plus the overlays you "
            "vouch for."
        ),
    )
    parser.add_argument(
        "--in-repo-catalogues", "--in-repo-catalogs",
        action="store_true",
        help=(
            "Load the catalogue data this repository's own .hypergumbo.toml "
            "names (its io_primitives overlays) for this run. Catalogue data "
            "inside the analysed repository is off unless you opt in, so a "
            "repository cannot change what is checked about it; "
            "`hypergumbo trust-catalogues PATH` opts in for one "
            "repository instead of one run."
        ),
    )
    parser.add_argument(
        "--io-primitives",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "An I/O primitive overlay YAML for this run. Repeatable; a later "
            "path outranks an earlier one, and all outrank the built-in "
            "catalog on qualified-name match. The built-in catalog stays "
            "to the standard library by design, so third-party libraries "
            "(requests, httpx, ...) are declared in an overlay. For a "
            "persistent one use $XDG_CONFIG_HOME/hypergumbo/io_primitives.d/ "
            "(`hypergumbo init-catalogs` seeds the community overlays there); "
            "`hypergumbo catalog-inventory --guide` prints the catalogue guide."
        ),
    )


def _split_community_overlays(
    origins: "list[tuple[Path, str]]",
) -> "tuple[list[tuple[Path, str]], list[tuple[Path, str]]]":
    """``(kept, omitted)``: drop overlays declaring ``provenance: community``, and say which.

    ``--no-default-overlays`` omits COMMUNITY rows (ADR-0061 ruling 5,
    INV-fikoh), and the tier is the file's own line (ruling 3), so a community
    copy in io_primitives.d -- the ones ``init-catalogs`` seeds -- goes with
    the shipped originals, and so does one named by flag or claims file. A
    path that does not exist is kept for the real load to refuse.
    """
    kept, omitted = _partition_community_overlays(origins)
    _notice_omitted_community([p for p, _ in omitted], "overlay(s)")
    return kept, omitted


def _partition_community_overlays(
    origins: "Sequence[tuple[Path, str]]",
) -> "tuple[list[tuple[Path, str]], list[tuple[Path, str]]]":
    """``(yours, community)``: overlays split by their own provenance line.

    The one question both halves of ADR-0061 ruling 3 ask of an I/O overlay:
    ``--no-default-overlays`` drops the community half before the load
    (:func:`_split_community_overlays`), and verify-claims' report lists a
    loaded community file a flag or claims file named as a community row,
    not user-supplied input. A path that does not exist is "yours", for the
    real load to refuse.
    """
    from .io_boundary import overlay_declares_community

    yours: "list[tuple[Path, str]]" = []
    community: "list[tuple[Path, str]]" = []
    for path, origin in origins:
        if path.is_file() and overlay_declares_community(path):
            community.append((path, origin))
        else:
            yours.append((path, origin))
    return yours, community


def _notice_omitted_community(paths: "Sequence[Path]", noun: str) -> None:
    """The one stderr line ``--no-default-overlays`` prints per family it trims."""
    if paths:
        print(
            f"--no-default-overlays: omitted {len(paths)} {noun} that "
            f"declare provenance: community: "
            f"{', '.join(str(p) for p in paths)}.",
            file=sys.stderr,
        )


def _split_named_taint_files(
    named: "Mapping[str, tuple[Sequence[Path], Sequence[Path]]]",
    include_community: bool,
) -> "tuple[dict[str, tuple[list[Path], list[Path]]], list[tuple[Path, str, str]], list[tuple[Path, str, str]]]":
    """``(yours, community, omitted)`` for the taint files flags and claims file named.

    ADR-0061 ruling 3: the tier is the file's own line, whatever named it, and
    the loader (:func:`~.taint.load_full_taint_catalog`) puts a
    ``provenance: community`` file in the community layer however it arrived.
    This is the same partition for the report, so the report cannot describe a
    file differently from how it loaded:

    - ``yours`` -- ``{family: (cli, claims_file)}``, each path as the operator
      wrote it, minus community files (a directory stays while it holds any
      file of theirs). These are the user-supplied layers a verdict rests on.
    - ``community`` -- ``(path, origin, family)`` for each community file
      that loaded: it added sources and sinks, and its sanitizers were
      withheld. Empty under ``--no-default-overlays``.
    - ``omitted`` -- the same records for each community file
      ``--no-default-overlays`` dropped: named, and never read. The user's
      ``taint_*.d`` channels and ``function_summaries.d`` are included here
      (origin ``user_channel``), since the flag drops theirs too -- the
      summary loader reads the same line (ADR-0061 ruling 3); a loaded
      community channel file is already in ``tiers.community`` and needs no
      second listing.

    Paths are the ones the load already resolved successfully, so the
    resolution here cannot raise.
    """
    from .taint import _resolve_catalog_paths, split_community_files

    yours: "dict[str, tuple[list[Path], list[Path]]]" = {}
    community: "list[tuple[Path, str, str]]" = []
    for family, origins in named.items():
        kept: "list[list[Path]]" = []
        for origin, paths in zip(("cli", "claims_file"), origins, strict=True):
            mine_raw: "list[Path]" = []
            for raw in paths:
                mine, theirs = split_community_files(
                    _resolve_catalog_paths([Path(raw)]))
                if mine or not theirs:
                    mine_raw.append(Path(raw))
                community += [(p, origin, family) for p in theirs]
            kept.append(mine_raw)
        yours[family] = (kept[0], kept[1])
    if include_community:
        return yours, community, []
    omitted = [
        (p, "user_channel", family) for family in named
        for p in split_community_files(user_channel_files(family))[1]
    ] + community
    _notice_omitted_community(
        [p for p, _, _ in omitted], "taint catalogue file(s)")
    from .function_summaries import split_community_summary_files

    summaries = [
        (p, "user_channel", "function_summaries") for p in
        split_community_summary_files(user_channel_files("function_summaries"))[1]
    ]
    _notice_omitted_community(
        [p for p, _, _ in summaries], "function-summary file(s)")
    return yours, [], omitted + summaries


def _loaded_catalogue_files(
    languages: "Iterable[str]",
    io_overlays: "Sequence[Path]",
    *,
    include_default_overlays: bool,
    taint_paths: "Optional[Mapping[str, Sequence[Path]]]",
    cli_named: "Sequence[Path]" = (),
) -> "list[Any]":
    """Every catalogue file a verify-claims run read, for ADR-0061 ruling 5.

    ``cli_named`` are the paths the command-line flags named (a directory
    stands for its YAML files); each file among them is marked ``named``, so
    it is ``yours`` even inside the repository (ruling 1, WI-dagun).

    The I/O catalogue each language loaded (and its parent), the shipped
    community defaults unless omitted (``include_default_overlays=False`` also
    drops the shipped community taint and summary files, as the run does),
    and every overlay path. When the taint
    catalogue loaded (``taint_paths`` is not ``None``): the shipped taint and
    function-summary files, the files the flags and claims file named (a
    directory stands for its YAML files), the user's taint channels and the
    user's function_summaries.d -- a community one of these only when
    community rows loaded, since its tier is its own line whatever named it.
    Then the user's analysis-stage channels (frameworks.d, dataflow_patterns.d,
    library_signatures.d), marked ``stage="analysis"``.

    NOT LISTED: the shipped files of the analysis-stage families (frameworks,
    dataflow_patterns, library_signatures, cfg_nodes, url_folding). They shape
    the graph the verdict reads, and which of them the analysis consulted is
    not recorded in the graph.
    """
    from .function_summaries import (
        get_summaries_dir,
        split_community_summary_files,
    )
    from .io_boundary import default_overlays, shipped_catalog_paths
    from .taint import (
        _TAINT_SANITIZERS_DIR,
        _TAINT_SINKS_DIR,
        _TAINT_SOURCES_DIR,
        _declares_community_file,
        _resolve_catalog_paths,
    )
    from .verify_claims import LoadedCatalogueFile

    named = {p.resolve() for p in _resolve_catalog_paths(
        [p for p in cli_named if p.exists()])}

    def F(family: str, path: Path, shipped: bool, stage: str = "verify") -> Any:
        return LoadedCatalogueFile(
            family, path, shipped, stage,
            named=not shipped and Path(path).resolve() in named,
        )

    files: "list[Any]" = []
    for lang in sorted(set(languages)):
        files += [F("io_primitives", p, True) for p in shipped_catalog_paths(lang)]
        if include_default_overlays:
            files += [F("io_primitives_overlays", o.path, True)
                      for o in default_overlays(lang)]
    files += [F("io_primitives", Path(p), False) for p in io_overlays
              if Path(p).is_file()]
    if taint_paths is not None:
        for family, directory in (
            ("taint_sources", _TAINT_SOURCES_DIR),
            ("taint_sinks", _TAINT_SINKS_DIR),
            ("taint_sanitizers", _TAINT_SANITIZERS_DIR),
        ):
            files += [F(family, p, True) for p in sorted(directory.glob("*.yaml"))
                      if include_default_overlays
                      or not _declares_community_file(p, shipped=True)]
        shipped_summaries = sorted(get_summaries_dir().glob("*.yaml"))
        files += [F("function_summaries", p, True) for p in (
            shipped_summaries if include_default_overlays
            else split_community_summary_files(shipped_summaries)[0])]
        for family, paths in taint_paths.items():
            # The operator's taint channel for this family (WI-mimap). Like
            # the shipped files, a community file -- whatever named it -- is
            # listed only when the run loaded it (ADR-0061 ruling 3).
            files += [F(family, p, False)
                      for p in [*_resolve_catalog_paths(list(paths)),
                                *user_channel_files(family)]
                      if include_default_overlays
                      or not _declares_community_file(p)]
        user_summaries = user_channel_files("function_summaries")
        files += [F("function_summaries", p, False) for p in (
            user_summaries if include_default_overlays
            else split_community_summary_files(user_summaries)[0])]
    for family in ("frameworks", "dataflow_patterns", "library_signatures"):
        files += [F(family, p, False, "analysis")
                  for p in user_channel_files(family)]
    return files


def _opted_in_repo_overlays(
    args: argparse.Namespace, repo_root: Path, in_repo: "list[Path]",
) -> "list[Path]":
    """The project tier's overlays, if the operator opted in; else none.

    ADR-0061 ruling 4 (INV-hamin). ``<repo>/.hypergumbo.toml`` is catalogue
    data the analysed repository supplies, and a repository that ships an
    overlay granting completeness to its own egress module can turn a real
    exfiltration into a clean verdict. So its paths load only on
    ``--in-repo-catalogues`` or a recorded grant (``trust-catalogues``). With
    neither, the run says once what it did not load and how to opt in; after
    a recorded decline it stays quiet (ADR-0045 ruling 8).
    """
    from .in_repo_catalogues import read_in_repo_decision

    if not in_repo:
        return []
    if getattr(args, "in_repo_catalogues", False):
        return list(in_repo)
    decision = read_in_repo_decision(repo_root)
    if decision:
        return list(in_repo)
    if decision is None:
        print(
            f"NOTE: {repo_root / '.hypergumbo.toml'} names in-repo catalogue "
            f"data that was NOT loaded: {', '.join(str(p) for p in in_repo)}. "
            f"Catalogue data inside the analysed repository loads only when "
            f"you opt in: --in-repo-catalogues for this run, or "
            f"`hypergumbo trust-catalogues {repo_root}` for this repository "
            f"(add --revoke to record a refusal and silence this note).",
            file=sys.stderr,
        )
    return []


def _disclose_io_overlays(paths: "list[Path]") -> None:
    """Say that a boundary result was computed with user-supplied primitives.

    A reader comparing two runs must be able to tell that the catalogue was
    extended; an overlay that silently changed the boundary set would make an
    io-boundaries diff unattributable.
    """
    if paths:
        print(
            f"Loaded {len(paths)} I/O primitive overlay(s) beyond the "
            f"shipped catalogues: "
            f"{', '.join(str(p) for p in paths)}. Overlay entries override "
            f"built-in catalog entries on qualified-name match; later paths "
            f"override earlier ones.",
            file=sys.stderr,
        )
    _warn_community_overlays(paths)


def _warn_community_overlays(paths: "Iterable[Path]") -> "list[Path]":
    """Name each loaded overlay that declares ``provenance: community``.

    ADR-0061 ruling 3 (INV-lamap): the tier is the file's own line, so a
    community file loaded from the user's io_primitives.d -- where
    ``init-catalogs`` seeds copies of the shipped overlays -- is still
    community: its rows add detections but never count as examined, and its
    ``module_completeness`` grants are withheld. The run says so, names the
    withheld modules, and says how to vouch: delete the line.

    Returns the community paths named (for testability).
    """
    from .io_boundary import (
        load_overlay_catalog,
        load_yaml_strict,
        overlay_declares_community,
    )

    named: "list[Path]" = []
    described: "list[str]" = []
    withheld_lines: "list[str]" = []
    for path in paths:
        path = Path(path)
        # A missing or malformed file is the REAL load's to report, loudly and
        # with its own exit code; this notice only describes a file that loads.
        if not path.is_file():
            continue
        if not overlay_declares_community(path):
            continue
        named.append(path)
        retrieved = (load_yaml_strict(
            path.read_text(encoding="utf-8"), origin=str(path),
        ) or {}).get("retrieved", "undated")
        described.append(f"{path} (retrieved {retrieved})")
        withheld = sorted(load_overlay_catalog(path).module_completeness)
        if withheld:
            withheld_lines.append(
                f"   {path.name}: module_completeness grant(s) for "
                f"{', '.join(withheld)} are withheld."
            )
    if named:
        # ONE line for the set, not one per file: init-catalogs seeds a file
        # per community overlay, and a warning per file on every run is how a
        # notice stops being read.
        print(
            f"⚠  {len(named)} I/O overlay(s) declare provenance: community: "
            f"{', '.join(described)}. Their rows can add a detection but never "
            f"count as examined. To vouch for a file, delete its "
            f"`provenance: community` line.",
            file=sys.stderr,
        )
        for line in withheld_lines:
            print(line, file=sys.stderr)
    return named


@_restores_declaration
def cmd_io_boundaries(args: argparse.Namespace) -> int:
    """Display I/O boundary map for a repository (ADR-0016).

    Identifies call edges that reach I/O primitives and groups them by
    boundary type: ``fs_read``, ``fs_write``, ``net_send``, ``net_recv``,
    ``subprocess``, ``env_read``, ``host_info_read``, ``env_write``,
    ``ipc_send``, ``ipc_recv``, ``browser_storage_write``,
    ``browser_storage_read``, ``db_read``, ``db_write``, ``process_send``,
    ``logging``, ``navigation_read``, ``command_line_read``, and the
    disclosed-only ``net_listen``, ``ipc_listen``, ``db_compose``,
    ``command_launch`` and ``external_potential``, counted apart from the
    total. ``env_read`` is a
    CONFIGURATION read (environment variables, system properties, argv) and ``host_info_read`` is a host
    DESCRIPTION read (``runtime.GOOS``, ``os.uname``, ``navigator.platform``,
    ``pwd.getpwnam``); they are separate boundaries because each derives a
    different taint label (INV-tutar). Attribute-style primitives
    (``os.environ``, ``sys.argv``) are included via ``module_attr_ref``
    edges. Loads a cached behavior map or auto-runs analysis if needed.

    A ``--boundary`` or ``--primitive`` value that names nothing exits 2: an
    empty map with exit 0 reads as "this repository does no such I/O", which
    a misspelling cannot establish. A boundary type is checked before any
    analysis; a primitive is checked against the rows of the catalogues
    loaded for this repository's languages and the calls in its map (an
    ``external_potential`` call is named by no row).
    """
    repo_root = Path(args.path).resolve()

    boundary_filter = getattr(args, "boundary", None)
    if boundary_filter is not None:
        from .io_boundary import KNOWN_IO_BOUNDARIES

        rejected = _reject_unknown_choice(
            boundary_filter, KNOWN_IO_BOUNDARIES,
            subcommand="io-boundaries", noun="I/O boundary type (--boundary)",
            list_valid=True,
        )
        if rejected is not None:
            return rejected

    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=getattr(args, "input", None),
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    behavior_map = _load_command_substrate(input_path)
    raw_edges = behavior_map.get("edges", [])

    # Build lightweight edge objects for the tagging pass. Carry meta +
    # dst_ref so the ADR-0028 receiver gate / dst_ref lookup fire (WI-kumol).
    edges = _rehydrate_io_boundary_edges(raw_edges)

    # Detect languages in the graph
    from .io_boundary import IoPrimitiveOverlayError, compute_boundary_map

    languages = {
        node.get("language") for node in behavior_map.get("nodes", [])
    } - {None, ""}

    # One resolver for every view (WI-tobit). Unsupported languages (no
    # catalog) are tracked apart from supported-but-zero-matches ones, so
    # "zero I/O detected" isn't silently indistinguishable from "language has
    # no catalog at all" (INV-javam).
    try:
        resolved = _resolve_io_catalogs(args, languages, repo_root=repo_root)
    except IoPrimitiveOverlayError as exc:
        # A bad overlay is NOT "no extra primitives" — that would read as a
        # clean repo. Fail loudly, like a bad --taint-sources path does.
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    catalogs = resolved.catalogs
    unsupported_languages = resolved.unsupported

    # Extract entrypoint IDs for reverse-trace
    entrypoint_ids = {
        ep.get("symbol_id", ep.get("node_id", ""))
        for ep in behavior_map.get("entrypoints", [])
    }

    # Build node lookup for human-readable caller names AND for IoChain
    # tier surfacing — passing nodes_by_id into compute_boundary_map lets
    # each chain carry its dst's supply_chain.tier so verify-claims /
    # sketch / external consumers can distinguish "first-party calls
    # first-party I/O" from "first-party calls tier-3 wrapper that may
    # reach the network" without per-library catalog growth.
    nodes_by_id: Dict[str, Any] = {n["id"]: n for n in behavior_map.get("nodes", [])}

    # Compute boundary map with entrypoint tracing AND tier lookup
    bmap = compute_boundary_map(
        edges, catalogs,
        entrypoint_ids=entrypoint_ids or None,
        nodes_by_id=nodes_by_id,
        # The names this repo publishes itself under (INV-vivok), so an
        # unresolved call into one is listed as the repository's own, by the
        # predicate verify-claims suppresses it by (WI-tobit).
        first_party_packages=collect_first_party_package_names(repo_root),
    )

    # Apply boundary/primitive/exclude-tests filters
    primitive_filter = getattr(args, "primitive", None)
    if primitive_filter:
        rejected = _reject_unknown_choice(
            primitive_filter,
            frozenset(
                p.qualified_name
                for catalog in catalogs.values() for p in catalog.primitives
            ) | frozenset(
                c.primitive for e in bmap.entries.values() for c in e.chains
            ),
            subcommand="io-boundaries",
            noun="I/O primitive (--primitive) in the catalogues loaded for "
                 "this repository or among its calls",
        )
        if rejected is not None:
            return rejected
    # Production-only is the default (WI-sifif). Tests can opt in to showing
    # everything by overriding exclude_tests=False; CLI users do the same via
    # --include-tests.
    exclude_tests = getattr(args, "exclude_tests", True)

    from .io_boundary import (
        BoundaryMapEntry,
        _build_reverse_graph,
        compute_leaf_rollups,
    )

    # When the filter path rebuilds BoundaryMapEntry it must also recompute
    # the leaf-caller roll-ups (WI-rubir, WI-darad) for the surviving
    # chain subset; otherwise leaf_callers / entry_points_per_leaf are
    # silently dropped (they default to empty on the dataclass), and
    # because exclude_tests=True is the default, every normal CLI
    # invocation hits this path.
    reverse_graph_for_filter: Optional[Dict[str, set[str]]] = None

    def _ensure_reverse_graph() -> Dict[str, set[str]]:
        nonlocal reverse_graph_for_filter
        if reverse_graph_for_filter is None:
            reverse_graph_for_filter = _build_reverse_graph(edges)
        return reverse_graph_for_filter

    def _is_test_chain(chain: Any) -> bool:
        src_node = nodes_by_id.get(chain.io_edge_src)
        if src_node:
            return _is_test_node(src_node.get("path", ""), src_node.get("meta"))
        return False

    # The calls whose I/O is UNKNOWN because their source was not analysed
    # (WI-pogar, ADR-0016 §7). Taken from the UNFILTERED bucket on purpose --
    # ``--boundary net_send`` asks about network sends, and an untraced call
    # may be one, so the disclosure must not vanish with the bucket it lives
    # in. Only the test filter applies: a test's untraced call is not a
    # production one, the same rule every chain here follows.
    untraced_chains = [
        c for c in (
            bmap.entries["external_potential"].chains
            if "external_potential" in bmap.entries else []
        )
        if not (exclude_tests and _is_test_chain(c))
    ]

    filtered_entries: Dict[str, BoundaryMapEntry] = {}
    for btype, entry in bmap.entries.items():
        if boundary_filter and btype != boundary_filter:
            continue

        chains = entry.chains

        # Filter by primitive
        if primitive_filter:
            chains = [c for c in chains if c.primitive == primitive_filter]

        # Filter out chains where the source symbol is in a test file
        if exclude_tests:
            chains = [c for c in chains if not _is_test_chain(c)]

        if not chains and (primitive_filter or exclude_tests):
            continue

        if primitive_filter or exclude_tests:
            leaf_callers, entry_points_per_leaf = compute_leaf_rollups(
                chains,
                _ensure_reverse_graph(),
                entrypoint_ids or None,
            )
            filtered_entries[btype] = BoundaryMapEntry(
                boundary=entry.boundary,
                chains=chains,
                entry_points=sorted({ep for c in chains for ep in c.entry_points}),
                primitives_used=sorted({c.primitive for c in chains}),
                leaf_callers=leaf_callers,
                entry_points_per_leaf=entry_points_per_leaf,
            )
        else:
            filtered_entries[btype] = entry

    # Output
    if _read_view_wants_json(args):
        if boundary_filter or primitive_filter or exclude_tests:
            from .io_boundary import (
                IO_BOUNDARIES_SCHEMA_VERSION,
                _DISCLOSED_ONLY_BOUNDARIES,
                disclosed_chain_count,
                untraced_modules,
            )

            # total_io_edges is the real/verified surface (excl
            # external_potential AND command_launch); both are disclosed
            # separately — same split as BoundaryMap.to_dict so the filtered
            # and unfiltered JSON paths agree (INV-pubom, WI-huhit, WI-foduh,
            # WI-javoh).
            filtered_total = sum(
                len(e.chains)
                for k, e in filtered_entries.items()
                if k not in _DISCLOSED_ONLY_BOUNDARIES
            )
            # ADR-0049. THIS PATH REBUILDS THE ENVELOPE BY HAND, so a new
            # disclosed-only bucket has to be added in BOTH homes or the two
            # JSON paths disagree (INV-pubom); the envelope key-lock test
            # catches that drift. The count itself
            # comes from the one helper ``BoundaryMap`` uses (WI-fasap).
            output = {
                # Pin the io-boundaries envelope schema_version on
                # the filtered path too; the unfiltered path inherits it
                # from ``BoundaryMap.to_dict``.
                "schema_version": IO_BOUNDARIES_SCHEMA_VERSION,
                "total_io_edges": filtered_total,
                "external_potential_edges": disclosed_chain_count(
                    filtered_entries, "external_potential"),
                "command_launch_edges": disclosed_chain_count(
                    filtered_entries, "command_launch"),
                "net_listen_edges": disclosed_chain_count(
                    filtered_entries, "net_listen"),
                "db_compose_edges": disclosed_chain_count(
                    filtered_entries, "db_compose"),
                "ipc_listen_edges": disclosed_chain_count(
                    filtered_entries, "ipc_listen"),
                # From ``untraced_chains``, not ``filtered_entries`` -- see
                # where that list is built (WI-pogar).
                "untraced_modules": untraced_modules(untraced_chains),
                "boundaries": {
                    k: v.to_dict() for k, v in sorted(filtered_entries.items())
                },
            }
        else:
            output = bmap.to_dict()
        # Expose the unsupported-language signal to programmatic consumers
        # (INV-javam). Empty list when every detected language has a catalog.
        output["unsupported_languages"] = unsupported_languages
        print(json.dumps(output, indent=2, sort_keys=True))
        return 0

    # Text-output suppression of the `external_potential` bucket (WI-mibag).
    # The bucket can dominate on large repos (nearly every chain) and drown
    # out the per-primitive signal —
    # but it remains useful, so JSON callers still get everything and
    # users can opt back in via `--show-external-potential` or by
    # targeting the bucket with `--boundary external_potential`.
    show_ep = getattr(args, "show_external_potential", False)
    ep_targeted = (boundary_filter == "external_potential")
    display_entries = filtered_entries
    if not show_ep and not ep_targeted and "external_potential" in filtered_entries:
        display_entries = {
            k: v for k, v in filtered_entries.items()
            if k != "external_potential"
        }

    if not display_entries and untraced_chains:
        # "No I/O boundary calls detected." over a call whose source was never
        # read is the "no I/O" ADR-0016 §7 forbids (WI-pogar). Say what is true:
        # nothing was CLASSIFIED, and the disclosure below says what is unknown.
        print("No classified I/O boundary calls detected.")
    elif getattr(args, "by_file", False):
        _print_io_boundaries_by_file(display_entries, nodes_by_id, repo_root)
    else:
        _print_io_boundaries_by_type(display_entries, nodes_by_id, bmap, repo_root)
    if untraced_chains:
        _print_untraced_disclosure(
            untraced_chains,
            bucket_shown="external_potential" in display_entries,
        )
    _print_unsupported_languages_notice(unsupported_languages)

    return 0


#: How the untraced disclosure names each ``untraced_modules`` group.
_UNTRACED_GROUP_LABELS: tuple[tuple[str, str], ...] = (
    ("third_party", "untraced dependency"),
    ("unknown", "dependency or runtime module (this language's standard "
                "library is not enumerated)"),
    ("stdlib", "standard-library module the catalogue has not enumerated"),
)
#: The ``first_party`` group's line (WI-tobit): printed apart, because these
#: calls are not into unanalysed source and verify-claims does not count them.
_UNTRACED_FIRST_PARTY_LABEL = (
    "the repository's own module, reached by a call the analysis did not "
    "resolve (not counted above, nor by verify-claims)"
)


def _print_untraced_disclosure(
    untraced_chains: list[Any], *, bucket_shown: bool,
) -> None:
    """Say that calls into unanalysed source have UNKNOWN I/O (WI-pogar).

    ADR-0016 §7: installed dependency source is not parsed by default, so a
    chain into it stops at a boundary stub, and the absence of a chain there is
    not the absence of I/O. These calls are the ``external_potential`` bucket,
    and this notice says what that bucket means rather than only that it
    holds unclassified calls into named external modules.

    Modules are grouped by the ``dst_ecosystem`` stamp so a dependency (the
    ``--trace-deps`` / overlay errand) is not confused with a runtime module
    the catalogue has not enumerated (a catalogue errand); where the language
    enumerates no standard library hypergumbo says it cannot tell. Printed
    whenever the population is non-empty, whatever ``--boundary`` or
    ``--primitive`` asked about.
    """
    from .io_boundary import (
        ECOSYSTEM_THIRD_PARTY,
        ECOSYSTEM_UNKNOWN,
        UNTRACED_FIRST_PARTY,
        untraced_modules,
    )
    from .verify_claims import _render_capped_names

    groups = untraced_modules(untraced_chains)
    n_calls = sum(1 for c in untraced_chains if not c.first_party)
    n_modules = sum(len(groups[key]) for key, _ in _UNTRACED_GROUP_LABELS)
    if n_calls:
        print(
            f"  I/O unknown: {n_calls} call(s) into {n_modules} "
            f"module(s) whose source was not analysed and that no catalogue "
            f"row classifies (the external_potential bucket, excluded from the "
            f"headline total) -- untraced, NOT evidence of no I/O.",
        )
    for key, label in _UNTRACED_GROUP_LABELS:
        if groups[key]:
            print(f"    {label}: {_render_capped_names(groups[key])}")
    if groups[UNTRACED_FIRST_PARTY]:
        print(
            f"  {_UNTRACED_FIRST_PARTY_LABEL}: "
            f"{_render_capped_names(groups[UNTRACED_FIRST_PARTY])}",
        )
    # The pointer to the listing goes with the I/O-unknown headline: when
    # every untraced call is into the repository's own code there is no
    # unknown I/O call to list, and the first-party line already names the
    # modules (WI-tobit).
    hint = (
        "" if bucket_shown or not n_calls else
        " Pass --show-external-potential to list the call sites (or use "
        "--boundary external_potential)."
    )
    dependency_note = (
        " Installed dependency source is not traced by default; "
        "set trace_deps = [\"<pkg>\", ...] (or \"all\") in the "
        "configuration to trace it, or classify these calls with an "
        "--io-primitives overlay."
        if groups[ECOSYSTEM_THIRD_PARTY] or groups[ECOSYSTEM_UNKNOWN] else ""
    )
    if hint or dependency_note:
        print(f"  {(dependency_note + hint).strip()}")


def _print_unsupported_languages_notice(
    unsupported_languages: list[str],
) -> None:
    """Emit an explicit notice when the repo contains languages with no I/O
    primitive catalog (INV-javam).

    Without this, the human-readable output for an unsupported language
    is indistinguishable from a genuinely I/O-free codebase — and
    downstream taint-flow trivially passes every claim on those
    languages (false security confidence). The notice runs to stderr so
    piping the boundary report to a file / grep / jq is unaffected.
    """
    if not unsupported_languages:
        return
    langs = ", ".join(unsupported_languages)
    print(
        f"\nNote: no I/O primitive catalog for language(s): {langs}. "
        "Zero boundaries reported for these languages does NOT mean "
        "the code is I/O-free — it means hypergumbo cannot detect I/O "
        "for this language yet.",
        file=sys.stderr,
    )


def _format_io_caller(
    symbol_id: str,
    nodes_by_id: Dict[str, Any],
    repo_root: Optional[Path] = None,
) -> str:
    """Format a symbol ID into a readable 'name (file:line)' string.

    Looks up the symbol in the node index for structured data; falls back
    to parsing the symbol ID string directly.
    """
    node = nodes_by_id.get(symbol_id)
    if node:
        name = node.get("name", "?")
        fpath = node.get("path", "")
        line = (node.get("span") or {}).get("start_line", "")
        display_path = _relativize(fpath, repo_root)
        if display_path and line:
            return f"{name} ({display_path}:{line})"
        if display_path:
            return f"{name} ({display_path})"
        return name

    # Fallback: parse from symbol ID
    parts = symbol_id.split(":")
    if len(parts) >= 5:
        name = parts[-2]
        raw_path = _extract_path_from_symbol_id(symbol_id)
        display_path = _relativize(raw_path, repo_root) if raw_path else ""
        span = parts[2] if len(parts) >= 3 else ""
        line = span.split("-")[0] if "-" in span else span
        if display_path and line:
            return f"{name} ({display_path}:{line})"
        if display_path:  # pragma: no cover — path extraction requires span pattern
            return f"{name} ({display_path})"
        return name
    return symbol_id


def _relativize(path: str, repo_root: Optional[Path]) -> str:
    """Make a path relative to repo_root if possible, for shorter display."""
    if not path or not repo_root:
        return path
    try:
        return str(Path(path).relative_to(repo_root))
    except ValueError:
        return path


def _print_io_boundaries_by_type(
    entries: Dict[str, Any],
    nodes_by_id: Dict[str, Any],
    bmap: Any,
    repo_root: Path,
) -> None:
    """Print I/O boundaries grouped by boundary type with call-site detail."""
    from .io_boundary import is_high_risk

    if not entries:
        print("No I/O boundary calls detected.")
        return

    # The headline canonical count is the REAL/verified I/O surface (excl
    # external_potential), matching JSON total_io_edges regardless of
    # --show-external-potential; external_potential is disclosed separately
    # (WI-huhit, WI-foduh).
    total = sum(
        len(e.chains) for k, e in entries.items() if k != "external_potential"
    )
    ep_n = (
        len(entries["external_potential"].chains)
        if "external_potential" in entries
        else 0
    )
    ep_note = (
        f"; +{ep_n} external_potential [unverified, excluded from total]"
        if ep_n
        else ""
    )
    print(f"I/O Boundary Map ({total} boundary calls{ep_note})\n")

    for boundary_type in sorted(entries.keys()):
        entry = entries[boundary_type]
        has_risk = any(is_high_risk(c.primitive) for c in entry.chains)
        risk_marker = " [HIGH RISK]" if has_risk else ""
        print(f"  {boundary_type}: {len(entry.chains)} call(s){risk_marker}")

        # Per-primitive counts and call sites
        prim_counts: Dict[str, int] = {}
        chains_by_prim: Dict[str, list["IoChain"]] = {}
        for chain in entry.chains:
            prim_counts[chain.primitive] = prim_counts.get(chain.primitive, 0) + 1
            chains_by_prim.setdefault(chain.primitive, []).append(chain)

        for prim in sorted(prim_counts.keys()):
            count = prim_counts[prim]
            risk_flag = " *** HIGH RISK ***" if is_high_risk(prim) else ""
            # The tier tag describes the boundary destination, not the
            # caller (WI-vumos). Render it on the primitive header line so the
            # referent is unambiguous. All chains hitting the same
            # primitive share the same dst, so we read tier from any one
            # of them.
            prim_tier_tag = ""
            for chain in chains_by_prim[prim]:
                if chain.dst_external_boundary and chain.dst_tier_name:
                    prim_tier_tag = (
                        f"  [tier-{chain.dst_tier} {chain.dst_tier_name}]"
                    )
                    break
            # An unclassified call into dependency source that was not
            # analysed -- its I/O is unknown, not absent (ADR-0016 §7, WI-pogar).
            if any(
                c.boundary == "external_potential"
                and c.dst_ecosystem == "third_party"
                for c in chains_by_prim[prim]
            ):
                prim_tier_tag += "  [untraced dependency]"
            print(f"    {prim} ({count}){risk_flag}{prim_tier_tag}")
            for chain in chains_by_prim[prim]:
                caller = _format_io_caller(chain.io_edge_src, nodes_by_id, repo_root)
                # external_potential chains for in_progress
                # source languages flag the absence-of-catalog-hit as
                # unreliable so the user knows the language's stdlib is
                # not yet provenance-validated. The unreliable flag stays
                # per-caller because it depends on the SOURCE language,
                # not the dst — different callers of the same primitive
                # from different source languages may differ.
                unreliable_tag = (
                    "  [unreliable]"
                    if chain.dst_classification_unreliable
                    else ""
                )
                print(f"      <- {caller}{unreliable_tag}")
                if chain.entry_points:
                    ep_names = [
                        _format_io_caller(ep, nodes_by_id, repo_root)
                        for ep in chain.entry_points
                    ]
                    print(f"         reachable from: {', '.join(ep_names)}")

        if entry.entry_points:
            print(f"    ({len(entry.entry_points)} entry point(s) reach this boundary)")
        print()


def _print_io_boundaries_by_file(
    entries: Dict[str, Any],
    nodes_by_id: Dict[str, Any],
    repo_root: Path,
) -> None:
    """Print I/O boundaries grouped by source file."""
    from collections import defaultdict

    from .io_boundary import is_high_risk

    if not entries:
        print("No I/O boundary calls detected.")
        return

    # Group all chains by source file
    chains_by_file: Dict[str, list["IoChain"]] = defaultdict(list)
    for entry in entries.values():
        for chain in entry.chains:
            raw_path = _extract_path_from_symbol_id(chain.io_edge_src)
            display_path = _relativize(raw_path, repo_root) if raw_path else "unknown"
            chains_by_file[display_path].append(chain)

    # Canonical count excludes external_potential (matches JSON
    # total_io_edges); external_potential disclosed separately (WI-huhit, WI-foduh).
    total = sum(
        len(e.chains) for k, e in entries.items() if k != "external_potential"
    )
    ep_n = (
        len(entries["external_potential"].chains)
        if "external_potential" in entries
        else 0
    )
    ep_note = (
        f"; +{ep_n} external_potential [unverified, excluded from total]"
        if ep_n
        else ""
    )
    print(f"I/O Boundary Map by File ({total} boundary calls{ep_note})\n")

    for filepath in sorted(chains_by_file.keys()):
        file_chains = chains_by_file[filepath]
        has_risk = any(is_high_risk(c.primitive) for c in file_chains)
        risk_marker = " [HIGH RISK]" if has_risk else ""
        print(f"  {filepath}: {len(file_chains)} call(s){risk_marker}")
        for chain in file_chains:
            caller = _format_io_caller(chain.io_edge_src, nodes_by_id, repo_root)
            risk_flag = " *** HIGH RISK ***" if is_high_risk(chain.primitive) else ""
            print(f"    [{chain.boundary}] {chain.primitive} <- {caller}{risk_flag}")
            if chain.entry_points:
                ep_names = [
                    _format_io_caller(ep, nodes_by_id, repo_root)
                    for ep in chain.entry_points
                ]
                print(f"      reachable from: {', '.join(ep_names)}")
        print()


def _build_ddg_for_verify_claims(
    repo_root: Path,
    candidate_languages: Optional[Sequence[str]] = None,
    analyzer_nodes: Optional[Sequence[dict[str, Any]]] = None,
) -> tuple[
    list["DdgEdge"],
    set[str],
    dict[str, dict[tuple[int, str], str]],
    dict[str, list[tuple[int, tuple[str, ...], tuple[str, ...]]]],
    set[str],
    dict[str, frozenset[str]],
    dict[str, list["ReturnStatement"]],
    dict[str, list[tuple[int, tuple[Optional[str], ...]]]],
    dict[str, tuple[str, ...]],
    dict[str, "DefinitionExposure"],
]:
    """Build aggregated DDG edges + symbol set + receiver hints for taint analysis.

    Thin adapter over :func:`hypergumbo_core.ddg_build.build_repo_ddg`; the
    walk/parse/solve pipeline itself lives there, because this module is
    scoped to argument parsing and command dispatch. Kept as a named
    function so ``cmd_verify_claims`` reads as one call; the force-import of
    the def/use extractors it calls lives in ``dataflow_scope``.

    Why the force-imports: ``register_def_use_extractor`` and
    ``register_ddg_language`` fire on first import of the language module,
    and nothing else in the verify-claims path imports them. Without this,
    every language silently produces CFGs with empty defines/uses and
    therefore zero DDG edges, and an extractor is left with no production
    caller.

    ``candidate_languages`` is the set the caller cares about (normally the
    languages the taint catalog covers for this repo); it is intersected
    with the registry *after* the force-imports, since the registry is
    empty until they run. Passing None means "every registered language".

    The fourth element is per-statement ``defines``/``uses`` (ADR-0017 §3a,
    INV-sadah): the DDG edge set alone cannot say WHICH variable defined at a
    line inherited a tainted one, and when a line defines two the walk needs
    to know. The CFG already carries it.

    The seventh is each function's own return statements (INV-komoj),
    which both propagators read to follow a returned source into its callers.
    It is filled with or without DDG edges, so a repository whose functions
    define nothing still gets it on the structural arm.

    The tenth is each walked function's ``DefinitionExposure`` (WI-buzup): the
    definitions another name may reach, over which the §3a walk withholds a
    refutation instead of removing a flow.

    Returns ``([], set(), {}, {}, set(), {}, {}, {}, {}, {})`` if the def/use
    extractors cannot be registered (tree-sitter unavailable) — the caller
    falls back to the structural pass in that case.
    """
    from .dataflow_scope import ensure_def_use_extractors_registered
    from .ddg_build import (
        analyzer_symbol_index,
        build_repo_ddg,
        registered_ddg_languages,
    )

    # Registration is an import side effect, so a def/use module nobody imports
    # registers nothing and its language is skipped by build_repo_ddg, even
    # when the extractor itself is fully tested. The import list is a second home for a fact the filesystem
    # already holds; test_ddg_language_wiring.py fails when the two disagree, so
    # a new extractor cannot be added and silently left unimported. It lives in
    # ``dataflow_scope`` because the coverage table needs the same registries
    # populated at the same moment, and two force-import sites would be two
    # things to drift.
    if not ensure_def_use_extractors_registered():  # pragma: no cover - hard dep
        # Empty forfeit set, not a populated one: with no extractors there are
        # no DDG edges either, so no walk runs and there is nothing to forfeit.
        # The fail-closed default lives at the point of USE (a function absent
        # from the set only qualifies because it was checked and covered), not
        # here, where the whole analysis is absent rather than incomplete.
        return [], set(), {}, {}, set(), {}, {}, {}, {}, {}

    available = registered_ddg_languages()
    if candidate_languages is None:
        languages = tuple(sorted(available))
    else:
        languages = tuple(sorted(set(candidate_languages) & available))

    # WI-mufag: the survey's own callable symbols, so a callable the analyzer
    # names after its binding is walked under exactly that id.
    result = build_repo_ddg(
        repo_root, languages, analyzer_symbol_index(analyzer_nodes or []),
    )
    return (
        result.ddg_edges,
        result.ddg_symbols,
        result.hints_by_caller,
        result.stmt_defuse,
        result.forfeit_refutation,
        result.unaccounted_names,
        result.return_spans,
        result.stmt_targets,
        result.params,
        result.exposure,
    )


def _census_languages(
    nodes: list[dict[str, Any]], include_non_production: bool = False,
) -> set[str]:
    """Which languages this repo contains, as the TAINT arm counts them.

    ``_taint_blind_reason`` runs two checks that must agree about what
    "present" means: this census (over NODES) decides which languages are
    SUPPORTED, and ``compute_boundary_coverage`` then asks whether each of them
    produced call edges — over a PRODUCTION-SCOPED edge list. So the census is
    production-scoped too: unscoped, it would count a language present only as
    test fixtures while that language's edges are deliberately excluded, and
    the pair would read as analyzer blindness ("supported language(s) ... were
    analyzed but produced no call edges"). Sharing the predicate is not enough
    when the callers run it over different populations (INV-sarum, INV-motos).

    WHY PRODUCTION-SCOPED and not the other direction: ``SECURITY.md``'s scope
    statement (WI-kozos) declares that the audit covers the INSTALLED CLI, so a
    fixture is not part of what the claims describe. This matches the
    production-only flow filter in ``verify_claims`` (WI-bifob), and
    ``--include-non-production-sources`` widens BOTH so the two cannot
    disagree in either direction.

    SCOPED BY PRESENCE IN PRODUCTION SOURCE, NEVER BY HAVING PRODUCED EDGES.
    The narrower-looking version — keep only languages that emitted scoped call
    edges — is wrong in a way that is easy to miss and expensive: it also drops
    a language that IS production code and emits nothing, which is exactly the
    case (e.g. Kotlin, with most of its catalogued sinks unreachable) that this
    check exists to flag. That would turn the blindness signal (F69.A1) into a
    silent pass. Pinned by
    ``test_a_PRODUCTION_language_that_emits_nothing_STILL_blocks``.

    The classifier is IMPORTED, not re-derived — ``symbol_source_scope`` is the
    same predicate the flow filter and the edge scoping already run (L53: a
    second home for one fact drifts immediately).

    PRESENCE MEANS A SOURCE FILE, NOT A REFERENCE TARGET. A synthetic
    ``<external>`` node exists BECAUSE some file — possibly a fixture —
    referenced it, so counting it as evidence of presence would keep
    fixture-only languages in the census and invert its meaning.
    ``names_no_source_file`` is the shared predicate for that (also used by
    ``sketch._map_source_paths``).
    """
    from .paths import names_no_source_file
    from .verify_claims import SOURCE_SCOPE_PRODUCTION, symbol_source_scope

    languages: set[str] = set()
    for node in nodes:
        lang = node.get("language")
        if not lang or names_no_source_file(node.get("path")):
            continue
        if include_non_production:
            languages.add(lang)
            continue
        if symbol_source_scope(node.get("id", "")) == SOURCE_SCOPE_PRODUCTION:
            languages.add(lang)
    return languages


def _taint_census_edges(
    raw_edges: list[dict[str, Any]], include_non_production: bool,
) -> list[dict[str, Any]]:
    """The edges the taint blindness checks count: production-sourced ones
    unless ``include_non_production`` (INV-dabuf; see the comment in
    :func:`_taint_blind_reason`)."""
    from .verify_claims import SOURCE_SCOPE_PRODUCTION, symbol_source_scope

    return [
        edge for edge in raw_edges
        if include_non_production
        or symbol_source_scope(edge.get("src", "")) == SOURCE_SCOPE_PRODUCTION
    ]


def _uncatalogued_code_languages(
    unsupported_taint_languages: list[str],
    census_edges: list[dict[str, Any]],
) -> list[str]:
    """Languages with no taint catalogue that make calls in ``census_edges``,
    sorted. The build-target linker's synthetic calls do not count (WI-mital)."""
    from .verify_claims import is_synthetic_build_target_call

    languages_with_calls = {
        edge.get("src", "").split(":", 1)[0]
        for edge in census_edges
        if edge.get("type") == "calls" and ":" in edge.get("src", "")
        and not is_synthetic_build_target_call(edge)
    }
    return sorted(set(unsupported_taint_languages) & languages_with_calls)


def _sink_zone_gaps(
    claims: list[Any],
    taint_catalog: Any,
    present_languages: AbstractSet[str],
    flow_languages_by_label: Mapping[str, AbstractSet[str]],
) -> dict[tuple[str, str], Any]:
    """What each taint claim's sink zone cannot see, per language (INV-pivam).

    EVERY BUILT-IN ZONE is judged this way (WI-sojok): ADR-0060's and every
    I/O-derived one (``taint.builtin_sink_zones``). The no-catalogue gate asks
    whether a language has a taint catalogue at all, not whether it has a sink
    in THIS claim's zone, and any zone can be empty for a language whose
    catalogue is otherwise full: Go has no ``code_execution`` sink and no
    ``database`` sink, so without this check "untrusted input never reaches a
    database" would read ``confirmed`` on a Go repo calling ``db.Exec``. A zone
    a language can never have (``browser_storage`` outside JS) withholds too,
    as ``code_execution`` does: the tool cannot tell "no such sink exists" from "no row
    names it". A zone only a project catalogue declares is not judged: its
    sinks are where the project put them. A zone whose sinks for a language
    are all COMMUNITY rows is reported apart (``community_only_languages``)
    and withholds the same way (WI-mizog, ADR-0061 ruling 2).

    ``present_languages`` are the taint-supported languages with production
    source in the repo (the census that decides support), narrowed to the
    languages a flow of the claim can be in when its label is project-declared
    (WI-rusil). Presence is by source file, not by call edge: a JS file whose
    only injection is ``new Function(s)`` emits no call edge at all, which is
    the case this gate exists for. A language with no taint catalogue is the
    blindness gate's to report.
    """
    from .taint import builtin_sink_zones, shipped_non_boundary_sink_zones
    from .verify_claims import SinkZoneGap

    zones = shipped_non_boundary_sink_zones()
    judged = builtin_sink_zones()
    gaps: dict[tuple[str, str], Any] = {}
    for claim in claims:
        tf = claim.constraint_taint_flow
        if tf is None or tf.prohibited_sink_zone not in judged:
            continue
        key = (tf.source_taint, tf.prohibited_sink_zone)
        if key in gaps:
            continue
        present = set(present_languages)
        if tf.source_taint in flow_languages_by_label:
            present &= set(flow_languages_by_label[tf.source_taint])
        zone = tf.prohibited_sink_zone
        in_zone = {
            lang: [s for s in taint_catalog.sinks_for_language(lang) if s.zone == zone]
            for lang in present
        }
        uncovered = sorted(lang for lang, sinks in in_zone.items() if not sinks)
        # WI-mizog: a zone covered by community rows alone is not covered --
        # ADR-0061 ruling 2 lets them add findings, never clean a verdict.
        community_only = sorted(
            lang for lang, sinks in in_zone.items()
            if sinks and all(s.community for s in sinks)
        )
        unreached = tuple(sorted(
            (lang, shapes) for lang, shapes in zones.get(zone, {}).items()
            if lang in present and lang not in uncovered
        ))
        if uncovered or unreached or community_only:
            gaps[key] = SinkZoneGap(
                zone=zone, uncovered_languages=tuple(uncovered),
                unreached_shapes=unreached,
                community_only_languages=tuple(community_only),
            )
    return gaps


def _languages_a_flow_can_be_in(
    origins: AbstractSet[str], census_edges: list[dict[str, Any]],
) -> frozenset[str]:
    """The languages a flow starting in ``origins`` can continue in, in-process.

    WI-rusil's rule is about where a flow STARTS, and a flow that leaves its
    language through a subprocess launch or a network call is judged by those
    sink zones. But some languages call each other DIRECTLY (java and kotlin on
    one JVM, a C extension under python), and a flow continues through such a
    call with no crossing to judge. So every language a present call edge
    enters from a language already in the set is added, to a fixed point.

    Edges are used only to ADD a language, never to remove one: the absence of
    a cross-language edge is not trusted as evidence (that is the fail-open
    reachability form WI-rusil rejects), and its only effect here is that a
    language is left out which a recall gap hid.
    """
    languages = set(origins)
    cross: dict[str, set[str]] = {}
    for edge in census_edges:
        if edge.get("type") != "calls":
            continue
        src_lang = edge.get("src", "").split(":", 1)[0]
        dst_lang = edge.get("dst", "").split(":", 1)[0]
        if src_lang and dst_lang and src_lang != dst_lang:
            cross.setdefault(src_lang, set()).add(dst_lang)
    frontier = list(languages)
    while frontier:
        for reached in cross.get(frontier.pop(), ()):
            if reached not in languages:
                languages.add(reached)
                frontier.append(reached)
    return frozenset(languages)


def _taint_blind_reason(
    has_taint_claims: bool,
    unsupported_taint_languages: list[str],
    raw_edges: list[dict[str, Any]],
    taint_supported_languages: set[str],
    catalogs: dict[str, Any],
    include_non_production: bool = False,
    first_party_packages: Optional[set[str]] = None,
    source_languages: Optional[AbstractSet[str]] = None,
    repo_root: "Path | None" = None,
    ecosystem_of: "Callable[[str], Optional[str]] | None" = None,
) -> tuple[str | None, list[str]]:
    """Why a taint claim cannot be confirmed, and any opaque launch sites.

    ``source_languages`` (WI-rusil) scopes BOTH checks to the languages a
    flow of the claim can be in (see :func:`_languages_a_flow_can_be_in`);
    ``None`` counts every language, which is the answer for every built-in
    label.

    Returns ``(reason, opaque_sites)``. ``reason`` is ``None`` when the
    analysis could look. ``opaque_sites`` is non-empty ONLY when named launch
    sites are the SOLE blocker (ADR-0016 §4) — the verdict layer then QUALIFIES
    the claim rather than withholding it. The pair travels together because a
    bare string cannot distinguish "could not look" from "looked everywhere
    except these named doors", which is the whole point of the fourth verdict.


    TWO WAYS the taint analysis fails to look:

    * **No catalogue.** PHP has no taint sources/sinks, so
      ``file_put_contents("/tmp/out", $_GET['payload'])`` produces no findings
      and the claim would come back ``confirmed`` at exit 0. Computed as
      ``unsupported_taint_languages``.

    * **Catalogue but blind.** Kotlin HAS a taint catalogue, so it never
      appears in the list above, yet it emits no call edge at all for an
      external instance-method call — most of its catalogued sinks. A
      Kotlin file reading a socket and writing it to disk would also return
      ``confirmed``, with nothing flagged anywhere in the output. This is the
      worse of the two: the tool claims support, finds nothing, and reports
      silence as safety.

    The second case reuses :func:`compute_boundary_coverage` rather than
    growing a second implementation of "did this language produce call
    edges" — it already answers exactly that question for boundary claims.

    Deliberately conservative: a language with a catalogue and genuinely no
    I/O also reports blind. That yields ``inconclusive`` on a clean repo,
    which is an honest "could not tell" rather than an unearned pass.

    A language that emits a few call edges while missing its external method
    calls (Kotlin) would look covered to an "any call edge" check; inside
    ``compute_boundary_coverage``, ``verify_claims.method_starved_modules``
    catches it, and ``test_language_with_a_token_call_edge_still_falsely_confirms``
    pins the verdict that is not ``confirmed``.
    """
    from .verify_claims import compute_boundary_coverage

    if not has_taint_claims:
        return None, []

    # ONLY CODE-BEARING LANGUAGES COUNT. A language that produced no call
    # edges has no call structure for a taint flow to travel through, so its
    # missing catalogue says nothing about this claim.
    #
    # This narrowing is not a nicety — without it the gate is useless.
    # Blocking on ``unsupported_taint_languages`` directly would report a repo
    # containing ONE yaml file (or json, or markdown — i.e. every real repo,
    # including one that merely keeps its own claims file in-tree)
    # inconclusive forever. `confirmed` would be unreachable, which is the
    # blanket-downgrade failure mode that makes a verdict worthless in the
    # other direction. Pinned by
    # test_taint_recall_corpus.test_python_source_without_any_sink_confirms,
    # whose fixture is a legitimately clean repo.
    # AND ONLY PRODUCTION CODE COUNTS, for the same reason the flow filter
    # already says so (INV-dabuf). ``verify_claims`` excludes test/fixture/
    # migration-SOURCED flows by default (WI-bifob) because a fixture reaching
    # a real primitive is a fixture doing its job, not the shipped application
    # doing it. Without the same scoping here, ONE fixture file in a language
    # with no taint catalogue would block EVERY claim in the repo — while a
    # flow out of that same file is discarded as non-production. One tool,
    # two answers about whether a fixture counts.
    #
    # The classifier is IMPORTED, not re-derived: ``symbol_source_scope`` is
    # the same predicate ``_source_scope`` runs over a flow's source symbol.
    #
    # SCOPED ONCE, CONSUMED BY BOTH CHECKS. The narrowing is applied to the
    # EDGE LIST rather than to the language set, so the census below and the
    # ``compute_boundary_coverage`` call further down walk the same population.
    # Narrowing only the first check would make this function give two
    # different answers about the same fixture: the census would stop naming
    # a fixture-only language while the verdict went on blocking, because the
    # second check still saw the fixture's edges. Sharing a predicate is not
    # enough when the callers run it over different populations (INV-motos).
    scoped_edges = _taint_census_edges(raw_edges, include_non_production)
    # SCOPED ON THE EDGE LIST, for the reason given above for the production
    # filter -- both checks must walk one population. A language the claim's
    # flows cannot be in drops out of the census AND of the coverage check
    # together (WI-rusil).
    if source_languages is not None:
        scoped_edges = [
            edge for edge in scoped_edges
            if edge.get("src", "").split(":", 1)[0] in source_languages
        ]
        # The supported-language set is scoped WITH the edges (INV-rorur):
        # left whole, every supported language outside the scope has no edge
        # in the scoped list and reads as "produced no call edges".
        taint_supported_languages = (
            set(taint_supported_languages) & set(source_languages)
        )
    # The build-target linker mints a ``calls`` edge from a Cargo ``[[bin]]``
    # symbol (language slot ``toml``) to the ``main()`` it names, so a
    # manifest would appear to make calls and block every claim over a Rust
    # binary crate on a file that performs no I/O (WI-mital). The predicate is
    # IMPORTED from ``verify_claims`` rather than re-derived, for the reason
    # the comment above gives about this function's two checks: applying the
    # rule to the I/O gate alone would still leave ``toml`` blocking THROUGH
    # THIS CENSUS.
    blind = _uncatalogued_code_languages(unsupported_taint_languages, scoped_edges)
    if blind:
        langs = ", ".join(blind)
        return (
            f"this repo contains code in language(s) with no taint catalogue "
            f"({langs}), so the analysis could not look for the flows this "
            f"claim forbids"
        ), []
    coverage = compute_boundary_coverage(
        scoped_edges, taint_supported_languages, catalogs,
        higher_fidelity_available=_higher_fidelity_backends_available(
            taint_supported_languages, repo_root=repo_root,
        ),
        first_party_packages=first_party_packages,
        ecosystem_of=ecosystem_of,
    )
    if not coverage.complete:
        # ADR-0016 §4: opaque launches QUALIFY rather than blind, but only when
        # they are the sole blocker — ``qualifying_only`` carries that test,
        # derived inside the coverage computation so this caller cannot arm it
        # wrongly. The sites ride alongside the reason; the verdict layer
        # decides what to do with them.
        return coverage.reason, (
            coverage.opaque_sites if coverage.qualifying_only else []
        )
    return None, []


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


def _verify_claims_boundary_vocabulary_help() -> str:
    """The ``boundary:`` vocabulary block of ``verify-claims --help``, DERIVED.

    ONE CLOSED SET, ONE HOME (WI-jizil). The help tells a claim author which
    ``constraint.boundary`` values are legal and promises that any other value
    fails with exit 2. ``load_claims`` keeps that promise against
    ``KNOWN_IO_BOUNDARIES``, which is ``all_io_boundary_names()`` over the
    io-boundary registry (ADR-0050). A hand-written copy of the same set in the
    help would drift by default: an author adding a boundary edits the
    registry and has no reason to suspect prose in cli.py restates it, so the
    validator would accept a value the help does not list (INV-dadu).

    Built from the registry when the parser is constructed, so the help and the
    validator cannot name different sets. Sorted, the order the validator's
    "unknown boundary" error prints. Only the enumeration is derived; the
    meaning of each value lives with the registry, and the help points at
    ``--show boundaries``, which prints the registry's own descriptions, and
    not at ``docs/concept-axes.md``: a ``pip install`` carries no ``docs/``.
    """
    import textwrap

    from .io_boundary_types import all_io_boundary_names

    names = textwrap.fill(
        ", ".join(sorted(all_io_boundary_names())),
        width=78,
        initial_indent="  ",
        subsequent_indent="  ",
        break_on_hyphens=False,
        break_long_words=False,
    )
    return (
        "Boundary values -- `boundary:` must be one of:\n"
        f"{names}\n"
        "This list is generated from the io-boundary registry, the\n"
        "set the validator checks; `verify-claims --show boundaries` gives\n"
        "each value's meaning.\n"
    )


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
    from .security_help import SHOW_TOPIC_SUMMARY
    from .security_show import SHOW_TOPICS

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

    from .verify_claims import (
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
    from .verify_claims import (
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

    from .io_boundary import IoPrimitiveOverlayError, compute_boundary_map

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
    from .verify_claims import load_extra_catalog_paths as _load_extras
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

    from .taint import (
        load_full_taint_catalog,
        propagate_taint_structural,
    )
    from .verify_claims import load_extra_catalog_paths

    # Assemble project-local taint catalog paths from CLI flags and the
    # ``extra_catalogs:`` key in the claims YAML (WI-votan). The two are kept
    # as DISTINCT layers (INV-hukug) — CLI flags (higher) override claims-file
    # extras (lower) on (module, name, kind), which override the built-in
    # catalog.
    # A shipped opt-in overlay (``--taint-overlay gecko_ipc``) is a pair of
    # files the run names by NAME instead of by path; it joins the CLI layer
    # ahead of the user's own files, so their rows outrank it.
    from .cxx_value_flow import CXX_VALUE_FLOW, ValueFlowReport, load_value_flow_rows
    from .taint import shipped_taint_overlay_paths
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
                from .function_summaries import load_function_summaries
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
        from .verify_claims import validate_taint_flow_vocabulary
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
            from .taint import overlays_declaring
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
            from .taint import (
                find_unfollowed_escapes,
                io_primitive_names,
                propagate_taint_ddg,
                user_rows_matching_no_call,
            )
            from .taint_refine import refine_external_edges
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
                from .taint import parameter_seeds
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
                from .taint import represented_ingress_callers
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
                from .cxx_value_flow import apply_value_flow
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
            from .function_summaries import load_function_summaries
            from .taint import withheld_community_summaries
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
        from .dataflow_scope import (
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
        from .taint import WALK_VERDICT_WITHHELD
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
        from .taint import load_builtin_taint_catalog, source_origin_languages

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
    from .verify_claims import catalog_provenance, render_catalog_provenance_text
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
    from .verify_claims import (
        render_unmatched_user_rows_text,
        unmatched_user_rows_dict,
    )
    languages_not_analysed: dict[str, int] = {}
    if taint_catalog is not None:
        from .taint import user_rows_in_unanalysed_languages

        languages_not_analysed = user_rows_in_unanalysed_languages(
            taint_catalog, taint_analysed_languages)

    if _read_view_wants_json(args):
        # A versioned top-level envelope, so metadata is extensible without
        # breaking consumers (WI-nulot, INV-gatog). The taint-coverage signal
        # (INV-javam) is machine-visible via `unsupported_taint_languages`
        # (empty when there are no taint claims or every touched language has
        # a catalog), mirroring the `io-boundaries --json` envelope.
        from .dataflow_scope import dataflow_scope_dict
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
        from .verify_claims import (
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
        from .dataflow_scope import render_dataflow_scope_text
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


def _registered_subcommands(parser: argparse.ArgumentParser) -> "set[str]":
    """The subcommand names the parser actually registers.

    ONE FACT, ONE HOME. Derived from the parser, so a command cannot exist
    and be unlisted. A hand-written set beside the did-you-mean guard would
    make adding a subcommand a two-edit operation with no gate on the second
    edit, and forgetting it does not fail loudly: the new command parses
    fine, then the guard rejects it as "not a valid subcommand" and
    helpfully suggests a DIFFERENT one (WI-talaz).
    """
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    return set()  # pragma: no cover - build_parser always adds subparsers


def _maybe_offer_repo_tier_examples(args: argparse.Namespace) -> None:
    """ADR-0047 ruling 9's offer, wrapped so it can never break a run.

    Made by ``init-catalogs`` (text output), and by no other command
    (WI-kipid): a prompt raised after any other subcommand would end a long
    analysis with a question unrelated to it. An offer is a courtesy. A courtesy that raises out of ``main`` and turns a
    successful analysis into a traceback is strictly worse than no offer, so
    every failure here is swallowed — the user simply is not asked, which is
    never wrong. The command's ``path``, when
    it took one, is handed over so the offer is not made while the analysed
    repository overlaps the destination (INV-kuroj).
    """
    path = getattr(args, "path", None)
    try:
        maybe_offer_repo_tier_examples(
            analysed=Path(path) if isinstance(path, str) else None)
    except Exception:  # pragma: no cover - defensive; see docstring
        pass


def cmd_catalog_inventory(args: argparse.Namespace) -> int:
    """What THIS installation knows, for the person using it (WI-vafit).

    Deliberately not ``scripts/yaml-catalog-index``. That view asks whether the
    registry is in sync with the tree, and it ships to nobody: ``scripts/`` is
    not in the wheel. This one answers the four questions a user actually has —
    what is loaded, what may I extend and where, does my language have a
    catalogue and is it finished, and why should I care.
    """
    if getattr(args, "guide", False):
        # The page ``docs/CATALOGUES.md`` is generated from, rendered from the
        # installed package: the help of several commands points here, and a
        # ``pip install`` carries no ``docs/``.
        from .catalogues_doc import render_catalogues_markdown
        from .security_help import for_reader

        print(for_reader(render_catalogues_markdown()))
        return 0

    inv = build_inventory(__version__)

    if getattr(args, "format", "text") == "json":
        print(json.dumps({
            "version": inv.version,
            "home": str(inv.home),
            "families": [{
                "directory": f.directory, "purpose": f.purpose, "adr": f.adr,
                "files": f.files, "extensible": f.extensible,
                "channel": f.channel,
                "channel_path": str(f.channel_path) if f.channel_path else None,
                "channel_scope": f.channel_scope,
                "channel_gated": f.channel_gated,
                "no_channel_reason": f.no_channel_reason,
                "read_now": f.read_now, "your_files": f.your_files,
                "consequence": f.consequence,
            } for f in inv.families],
            "languages": [{
                "language": lang.language, "status": lang.status,
                "rows": lang.rows, "shipped_overlays": lang.shipped_overlays,
                "unvouched_rows": lang.unvouched_rows,
            } for lang in inv.languages],
        }, indent=2))
        return 0

    print(f"hypergumbo {inv.version} — catalogue inventory")
    print(f"Your catalogue home: {inv.home}")
    print()
    print("FAMILIES — what this installation carries")
    print(f"  {'family':<24}{'files':>6}  {'yours':>5}  extend")
    for f in inv.families:
        if not f.extensible:
            extend = "no"
        elif f.read_now:
            extend = f"yes -> {f.channel}/"
        else:
            extend = f"declared ({f.channel}/) — NOT read yet"
        yours = str(f.your_files) if f.extensible else "-"
        print(f"  {f.directory:<24}{f.files:>6}  {yours:>5}  {extend}")
    print()
    print("WHY EACH ONE MATTERS")
    for f in inv.families:
        print(f"  {f.directory}")
        print(f"    {f.consequence}")
        if f.channel_scope:
            print(f"    Your rows apply to the '{f.channel_scope}' section only.")
        if f.channel_gated:
            print(f"    A user entry here rides {f.channel_gated}.")
        if f.no_channel_reason:
            print(f"    Not extensible: {f.no_channel_reason}")
    print()
    print("LANGUAGES — I/O primitive catalogues in this installation")
    print(f"  {'language':<14}{'rows':>6}{'unvouched':>11}  status")
    for lang in inv.languages:
        print(f"  {lang.language:<14}{lang.rows:>6}{lang.unvouched_rows:>11}  "
              f"{lang.status}")
    print()
    print("'unvouched' rows come from community overlays hypergumbo ships and "
          "does not")
    print("vouch for: they can ADD a finding but never license an all-clear. "
          "A status of")
    print("'in_progress' means that language's stdlib surface is not fully "
          "enumerated,")
    print("so a clean result there is weaker evidence than a clean result "
          "elsewhere.")
    return 0


def cmd_init_catalogs(args: argparse.Namespace) -> int:
    """ADR-0047 ruling 4 — materialize the user's catalogue home, on request.

    THIS IS THE ONLY PLACE HYPERGUMBO WRITES INTO A CONFIG DIRECTORY, and it
    runs only because someone typed the subcommand. Analysis never calls it:
    the shipped overlays load from the wheel, so materialization buys the
    ability to EDIT them and nothing else.
    """
    home = Path(args.home) if getattr(args, "home", None) else user_catalogue_home()
    result = materialize_catalogue_home(home, version=__version__)

    if getattr(args, "format", "text") == "json":
        print(json.dumps({
            "home": str(result.home),
            "created_dirs": [str(p) for p in result.created_dirs],
            "seeded": [str(p) for p in result.seeded],
            "skipped": [str(p) for p in result.skipped],
            "readme": str(result.readme),
            "seeded_from": __version__,
        }, indent=2))
        return 0

    print(f"Catalogue home: {result.home}")
    if result.created_dirs:
        print(f"  created {len(result.created_dirs)} director"
              f"{'y' if len(result.created_dirs) == 1 else 'ies'}")
    for path in result.seeded:
        print(f"  seeded  {path.relative_to(result.home)}")
    for path in result.skipped:
        print(f"  kept    {path.relative_to(result.home)} (already present)")
    if not result.seeded and not result.created_dirs:
        print("  nothing to do — already materialized")
    print()
    print("These are DELTAS, not a copy: the base catalogues stay inside "
          "hypergumbo")
    print("and keep updating with it. Community rows remain rows hypergumbo "
          "does not")
    print(f"vouch for. See {result.readme.name} in that directory.")
    # ADR-0047 ruling 9: the developer-audience offer of repo-tier overlay
    # EXAMPLES belongs to the one command about overlay files, after its own
    # output. Text output only: input() writes its prompt to stdout, which
    # would corrupt --format json (WI-kipid).
    _maybe_offer_repo_tier_examples(args)
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    """Show per-language configuration (dataflow patterns, IO primitives, etc.).

    Walks YAML config directories within the hypergumbo-core package and
    merges all config sections for the requested language into a single
    document.  Each section is loaded from a ``<lang>.yaml`` file in the
    corresponding config directory; missing files produce ``null`` for
    that section. A last section, ``security_analysis``, is computed and
    not read from a file: the I/O catalogue's status, the taint method
    (value walk, call path only, or none) and the shipped taint rows.

    WI-siran: discoverability for per-language config.
    """
    import yaml as _yaml

    from .catalog import all_known_languages

    lang = args.language.lower()
    fmt = args.format

    # `config <X>` reads per-language config, so X must be a known LANGUAGE —
    # not a framework/linker name or a typo (INV-gufod). Accepting any string
    # would silently return all-null sections with only a stderr warning
    # (exit 0), indistinguishable to a script from a real empty config.
    # A real language that simply has no config yaml is still valid (it hits
    # the `not found_any` warning below at exit 0); only non-languages error.
    known_languages = all_known_languages()
    if lang not in known_languages:
        import difflib
        close = difflib.get_close_matches(lang, sorted(known_languages), n=3, cutoff=0.5)
        print(
            f"hypergumbo config: error: '{args.language}' is not a known language.",
            file=sys.stderr,
        )
        if close:
            print(f"  Did you mean: {', '.join(close)}?", file=sys.stderr)
        return 2

    # Locate config directories relative to this package
    pkg_root = Path(__file__).parent
    config_dirs = {
        "dataflow_patterns": pkg_root / "dataflow_patterns",
        "io_primitives": pkg_root / "io_primitives",
        "function_summaries": pkg_root / "function_summaries",
    }

    merged: dict[str, Any] = {}
    found_any = False

    for section_name, config_dir in config_dirs.items():
        yaml_path = config_dir / f"{lang}.yaml"
        if yaml_path.exists():
            try:
                content = _yaml.safe_load(yaml_path.read_text())
                merged[section_name] = content
                found_any = True
            except Exception:
                merged[section_name] = None
        else:
            merged[section_name] = None

    if not found_any:
        print(
            f"Warning: no configuration found for language '{lang}'",
            file=sys.stderr,
        )

    # What security analysis runs for the language: not a YAML file of its
    # own, but the question the three sections above leave open.
    from .security_show import language_security_facts, language_security_text

    security_facts = language_security_facts(lang)
    merged["security_analysis"] = security_facts

    if fmt == "json":
        print(json.dumps(
            add_schema_envelope(merged, view="config", schema_version=READ_VIEW_SCHEMA_VERSION),
            indent=2, default=str,
        ))
    elif fmt == "yaml":
        print(_yaml.dump(merged, default_flow_style=False, sort_keys=False))
    else:
        # text format: pretty-printed summary
        print(f"Configuration for: {lang}")
        print("=" * 40)
        for section_name, content in merged.items():
            if section_name == "security_analysis":
                print(f"\n{section_name}:")
                for line in language_security_text(security_facts):
                    print(line)
            elif content is None:
                print(f"\n{section_name}: (not configured)")
            else:
                print(f"\n{section_name}:")
                if isinstance(content, dict):
                    for key in content:
                        if key == "language":
                            continue
                        val = content[key]
                        if isinstance(val, list):
                            print(f"  {key}: {len(val)} rule(s)")
                        else:
                            print(f"  {key}: {val}")  # pragma: no cover
                else:
                    print(f"  ({type(content).__name__})")  # pragma: no cover

    return 0


# Per-language test-coverage blind spots (WI-hular).
#
# `hypergumbo test-coverage` is a static analysis with high precision but
# limited recall: some tested functions are reported as untested (see
# _TEST_COVERAGE_RECALL_DISCLAIMER for the measured rate). The dispatch
# patterns below are the documented per-language sources of that
# recall gap. Surfacing them in the text output footer and the JSON
# ``caveats`` field (--help points to both) gives users a concrete reason to discount
# raw "untested" counts before acting on them.
_TEST_COVERAGE_PER_LANGUAGE_CAVEATS: dict[str, str] = {
    "java": (
        "Java: Spring MockMvc / Spring test runners and JUnit @ParameterizedTest "
        "providers dispatch through reflection and look like indirection from a "
        "static slice. Controllers exercised only via MockMvc may be reported "
        "untested."
    ),
    "kotlin": (
        "Kotlin: PSI visitor patterns (Detekt / Compiler plugin tests) drive "
        "production code via visitor-pattern reflection that is not visible to "
        "the static call graph. Visitor leaves may be reported untested."
    ),
    "go": (
        "Go: tests that drive code via YAML/JSON reflection (config-driven "
        "table tests, encoding/json round-trip) call deserialization handlers "
        "without a direct call edge. Reflective handlers may be reported "
        "untested."
    ),
    "scala": (
        "Scala: ScalaTest / Specs2 macro-expanded suites and Cats Effect "
        "test runners produce dispatch the static analyzer cannot see. "
        "Effects under IO/Resource may be reported untested."
    ),
    "ruby": (
        "Ruby: RSpec ``described_class`` and Rails fixtures dispatch via "
        "metaprogramming the static analyzer cannot see. Methods called only "
        "through stubbed-class indirection may be reported untested."
    ),
    "python": (
        "Python: pytest fixtures injected by name, ``parametrize`` / "
        "``mark.parametrize`` argument expansion, and patch.object decorators "
        "produce indirect dispatch the static analyzer may not trace. "
        "Fixture-only entry points may be reported untested."
    ),
    "javascript": (
        "JavaScript/Jest: ``describe.each`` / ``it.each``, dynamic "
        "``require``, and ESM tree-shaken re-exports break the static call "
        "graph. Indirect imports may be reported untested."
    ),
    "typescript": (
        "TypeScript/Jest: ``describe.each`` / ``it.each``, dynamic "
        "``require``, and ESM tree-shaken re-exports break the static call "
        "graph. Indirect imports may be reported untested."
    ),
    "csharp": (
        "C#: xUnit ``[Theory]`` / ``[MemberData]`` providers and Moq/NSubstitute "
        "proxy dispatch are reflection-based and invisible to the static call "
        "graph. Methods exercised only through mocks may be reported untested."
    ),
}

_TEST_COVERAGE_RECALL_DISCLAIMER = (
    "test-coverage uses static analysis only and does not execute code. "
    "Empirical false-negative rate ~20% across measured languages "
    "(UAT 2026-04-13, 4 languages, n=hundreds): the tool has high "
    "precision (when it says a function is tested, it is) but limited "
    "recall (some genuinely-tested functions appear in 'Cold Spots': "
    f"{STATIC_TEST_REACH_BLIND_SPOT}). Treat 'untested' as 'unreached by "
    "static call graph', not 'definitely untested'."
)


def _test_coverage_caveats(detected_languages: set[str]) -> dict[str, object]:
    """Return the recall disclaimer and per-language caveats applicable
    to the given detected languages.

    Languages without a documented blind spot are silently skipped so
    output stays focused (no empty caveat lines).
    """
    per_language: dict[str, str] = {}
    for lang in sorted(detected_languages):
        caveat = _TEST_COVERAGE_PER_LANGUAGE_CAVEATS.get(lang)
        if caveat:
            per_language[lang] = caveat
    return {
        "recall_disclaimer": _TEST_COVERAGE_RECALL_DISCLAIMER,
        "per_language": per_language,
    }


@_restores_declaration
def cmd_jank(args: argparse.Namespace) -> int:
    """``hypergumbo jank``: churn over the history, joined to complexity, callers and tests.

    ADR-0065. The work is in :mod:`hypergumbo_core.jank`; this reads the
    options, joins a survey when one is given or cached (never running one:
    churn needs none, and says so in one line), and prints the text table or
    the ``jank.json`` document. ``--out`` also writes the document.
    """
    from .jank import report as jank_report
    from .jank.history import HistoryError
    from .jank.joins import join as jank_join
    from .terminal_text import visible

    repo_root = Path(args.path).resolve()
    options = jank_report.Options(
        period=args.period, fiscal_start_month=args.fiscal_start_month,
        tag_pattern=args.tags, include_mechanical=args.include_mechanical,
        depth=args.depth, recent=args.recent, exclude=tuple(args.exclude),
    )
    # The survey is read first, so a bad --input is refused (exit 2, naming
    # the path) before the history read, and never hidden behind its error.
    # It is read as every rereading command reads its map, so the map's
    # declared test inputs decide which files the untested column calls
    # tests, and the decorator puts the caller's declaration back after.
    survey = Path(args.input) if args.input else _discover_input_file(repo_root)
    behavior_map = _load_command_substrate(survey) if survey is not None else None
    try:
        payload = jank_report.build(repo_root, options)
    except (HistoryError, ValueError) as exc:
        # git's error quotes the repository's configuration and ref names:
        # shown, never obeyed, by the terminal (``terminal_text``).
        print(f"hypergumbo jank: {visible(str(exc), keep_newlines=True)}", file=sys.stderr)
        return 2
    if survey is not None and behavior_map is not None:
        jank_join(payload, behavior_map, survey, repo_root, band_files=args.top)
    document = add_schema_envelope(
        payload, view=jank_report.VIEW, schema_version=jank_report.JANK_SCHEMA_VERSION)
    if args.out:
        _write_out_file(Path(args.out), json.dumps(document, indent=2) + "\n")
    if args.format == "json":
        print(json.dumps(document, indent=2))
    else:
        print(jank_report.text_table(payload, top=args.top))
    return 0


@_restores_declaration
def cmd_split_suggest(args: argparse.Namespace) -> int:
    """``hypergumbo split-suggest``: how one long file could be cut into modules.

    ADR-0068. The work is in :mod:`hypergumbo_core.split_suggest`; this reads
    the options, finds the survey (``--input``, or the one ``survey`` cached;
    it never runs one, because the proposal needs the whole repository's
    edges and a fresh run would be slow and silent about it), turns FILE into
    the repository-relative path the survey writes, and prints the
    report (``--format text``, the default) or the ``split_suggest`` document
    (``--format json``). ``--out`` also writes what was printed. The file's own
    text and the survey's test files are read from under the repository root
    for the checks that are not edges (unrecorded uses, patch strings). A path
    that resolves outside the root (``..``, a symlink) is not read: the survey
    names those paths, and a survey can come from someone else.
    """
    from .split_suggest import report as split_report
    from .split_suggest import text as split_text
    from .terminal_text import visible

    repo_root = Path(args.path).resolve()
    survey = Path(args.input) if args.input else _discover_input_file(repo_root)
    if survey is None:
        from datetime import datetime

        from .sketch_embeddings import surveys_of_other_states, surveys_under_other_settings

        earlier = surveys_of_other_states(repo_root)
        others = surveys_under_other_settings(repo_root)
        if others:
            settings = others[0].parent.parent.name[16:] or "no backend, default settings"
            print(f"hypergumbo split-suggest: no survey of {visible(str(repo_root))} made with "
                  "this command's backends and settings. One of the repository as it is now, "
                  f"made with others ({visible(settings)}), is in the cache:\n"
                  f"  {visible(str(others[0]))}\n"
                  "Pass it with --input, or run 'hypergumbo survey' with the same --backend "
                  "flags as this command.", file=sys.stderr)
        elif earlier:
            made = datetime.fromtimestamp(earlier[0].stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            print(f"hypergumbo split-suggest: no survey of {visible(str(repo_root))} as it is "
                  f"now. The newest one in the cache was made {made}, and a file of the "
                  "repository, or hypergumbo itself, has changed since:\n"
                  f"  {visible(str(earlier[0]))}\n"
                  "Pass it with --input to read the repository as it was then, or run "
                  "'hypergumbo survey' again.", file=sys.stderr)
        else:
            print(f"hypergumbo split-suggest: no survey found for {visible(str(repo_root))}; "
                  "run 'hypergumbo survey' there first (a survey is cached per repository "
                  "root and per set of backends, so with the same --backend flags), "
                  "or pass --input", file=sys.stderr)
        return 2
    behavior_map = _load_command_substrate(survey)
    target = Path(args.file)
    if target.is_absolute() or (Path.cwd() / target).exists():
        try:
            rel = (Path.cwd() / target).resolve().relative_to(repo_root).as_posix()
        except ValueError:
            rel = target.as_posix()
    else:
        rel = target.as_posix()

    def read_text(relative: str) -> str | None:
        try:
            inside = (repo_root / relative).resolve()
            inside.relative_to(repo_root)
            return inside.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            return None

    source = read_text(rel)
    try:
        payload = split_report.build(
            behavior_map, rel, min_part_lines=args.min_part_lines,
            source=source, read_text=read_text)
    except split_report.SplitError as exc:
        why = (f"no file {rel!r} under {repo_root}; FILE is relative to the repository root"
               if source is None else
               f"{rel!r} is there, and the survey records {exc.stand_ins} route, event or "
               "call-site markers in it, which declare nothing a split could move"
               if exc.stand_ins else
               f"{rel!r} is there, but the survey records no definition in it "
               "(an empty file, a file the survey left out, or a survey older than the file)")
        print(f"hypergumbo split-suggest: {visible(str(exc))}: {visible(why)}", file=sys.stderr)
        return 2
    if args.format == "json":
        document = add_schema_envelope(
            payload, view=split_report.VIEW,
            schema_version=split_report.SPLIT_SUGGEST_SCHEMA_VERSION)
        rendered = json.dumps(document, indent=2) + "\n"
    else:
        rendered = split_text.render(payload)
    if args.out:
        _write_out_file(Path(args.out), rendered)
    print(rendered, end="")
    return 0


@_restores_declaration
def cmd_test_coverage(args: argparse.Namespace) -> int:
    """Estimate test coverage by analyzing which functions are called by tests.

    Identifies:
    - Most-called from tests: functions the most tests reach, ranked by
      tests per line of code
    - Cold spots: Functions not called by any tests (need coverage)
    """
    repo_root = Path(args.path).resolve()

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges = behavior_map.get("edges", [])

    # Build lookup tables
    nodes_by_id = {n["id"]: n for n in nodes}

    # Tests, targets, and the tests that reach each target: one rule, shared
    # with ``hypergumbo jank``'s untested column (reach_by_tests).
    from .reach_by_tests import tests_reaching

    test_symbols, target_symbols, tests_per_target = tests_reaching(nodes, edges)
    if not target_symbols:
        print("No functions found to analyze.", file=sys.stderr)
        return 0

    # Compute metrics
    # test_dense: (test_density, test_count, loc, target, test_names)
    test_dense: list[tuple[float, int, int, dict, list[str]]] = []
    cold_spots: list[tuple[dict, int, int | None]] = []

    for target_id, test_ids in tests_per_target.items():
        target = target_symbols[target_id]
        test_count = len(test_ids)
        loc = target.get("line_span") or 1  # Default to 1 to avoid division by zero

        if test_count == 0:
            # Cold spot - include LOC and complexity for prioritization
            complexity = target.get("cyclomatic_complexity")
            cold_spots.append((target, loc, complexity))
        else:
            # Tested function - calculate test density (tests per LOC)
            test_density = test_count / loc
            test_names = []
            for tid in test_ids:
                test_node = nodes_by_id.get(tid)
                test_names.append(_format_symbol_display_name(test_node, tid))
            test_dense.append((test_density, test_count, loc, target, test_names))

    # Sort hot spots by test density (descending) - tests per LOC
    test_dense.sort(key=lambda x: -x[0])

    # Sort cold spots by LOC (descending) - larger untested functions first
    cold_spots.sort(key=lambda x: -x[1])

    # Apply filters
    min_tests = args.min_tests
    max_tests = args.max_tests
    top_n = args.top

    if min_tests is not None:
        test_dense = [(d, c, loc, t, n) for d, c, loc, t, n in test_dense if c >= min_tests]
    if max_tests is not None:
        test_dense = [(d, c, loc, t, n) for d, c, loc, t, n in test_dense if c <= max_tests]

    # Compute summary stats
    total_functions = len(target_symbols)
    tested_functions = len([h for h in tests_per_target.values() if len(h) > 0])
    untested_functions = total_functions - tested_functions
    coverage_percent = (tested_functions / total_functions * 100) if total_functions > 0 else 0.0
    total_tests = len(test_symbols)

    # Collect detected languages so caveats only fire for the languages
    # actually present in the analyzed repo (WI-hular).
    detected_languages: set[str] = set()
    for node in nodes:
        lang = node.get("language")
        if lang:
            detected_languages.add(lang)
    caveats = _test_coverage_caveats(detected_languages)

    # Output
    if args.format == "json":
        # JSON output
        output = add_schema_envelope(
            {
                "caveats": caveats,
                "summary": {
                    "total_functions": total_functions,
                    "tested_functions": tested_functions,
                    "untested_functions": untested_functions,
                    "coverage_percent": round(coverage_percent, 1),
                    "total_tests": total_tests,
                },
                "test_dense": [],
                "cold_spots": [],
            },
            view="test-coverage",
            schema_version=READ_VIEW_SCHEMA_VERSION,
        )

        for density, test_count, loc, target, test_names in test_dense[:top_n] if top_n else test_dense:
            span = target.get("span") or {}
            output["test_dense"].append({
                "id": target["id"],
                "name": target.get("name", ""),
                "path": target.get("path", ""),
                "span": span,
                "test_count": test_count,
                "line_span": loc,
                "test_density": round(density, 2),
                "tests": sorted(test_names),
            })

        for target, loc, complexity in cold_spots[:top_n] if top_n else cold_spots:
            span = target.get("span") or {}
            entry: dict[str, object] = {
                "id": target["id"],
                "name": target.get("name", ""),
                "path": target.get("path", ""),
                "span": span,
                "test_count": 0,
            }
            if loc:
                entry["line_span"] = loc
            if complexity:
                entry["cyclomatic_complexity"] = complexity
            output["cold_spots"].append(entry)

        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        # Human-readable output
        print("Test Coverage Estimate")
        print("=" * 22)
        print(f"Total functions: {total_functions}")
        print(f"Tested: {tested_functions} ({coverage_percent:.1f}%)")
        print(f"Untested: {untested_functions}")
        print(f"Total test functions: {total_tests}")

        # Most-called-from-tests functions. The metric counts the tests
        # that reach a function, directly or through other calls, so
        # framing it as "redundant tests" inverts the actionable signal
        # (WI-fugut): a high count means a function is widely used in test
        # code, which is the opposite of redundant.
        display_hot = test_dense[:top_n] if top_n else test_dense[:20]
        if display_hot:
            print("\nMost-Called from Tests (functions reached most often by test code)")
            print("-" * 65)
            for density, test_count, loc, target, _ in display_hot:
                name = _format_symbol_display_name(target, target.get("id", ""))
                path = target.get("path", "")
                span = target.get("span") or {}
                start = span.get("start_line", 0)
                end = span.get("end_line", 0)
                print(
                    f"  {density:5.2f} edges/LOC  ({test_count:3} test-call edges,"
                    f" {loc:3} LOC)  {path}:{start}-{end}  {name}()"
                )
            print(
                "  (Counts inbound calls from test files; heavy use "
                "means widely-used, not over-tested.)"
            )

        # Cold spots
        display_cold = cold_spots[:top_n] if top_n else cold_spots[:20]
        if display_cold:
            print("\nCold Spots (untested - need coverage)")
            print("-" * 37)
            for target, loc, complexity in display_cold:
                name = _format_symbol_display_name(target, target.get("id", ""))
                path = target.get("path", "")
                span = target.get("span") or {}
                start = span.get("start_line", 0)
                end = span.get("end_line", 0)
                metrics = []
                if loc:
                    metrics.append(f"{loc} LOC")
                if complexity:
                    metrics.append(f"complexity: {complexity}")
                metrics_str = f"  [{', '.join(metrics)}]" if metrics else ""
                print(f"  {0:3} tests  {path}:{start}-{end}  {name}(){metrics_str}")

        # Show if results were truncated
        if top_n and (len(test_dense) > top_n or len(cold_spots) > top_n):
            print(f"\n(Showing top {top_n}. Use --top to see more.)")

        # Emit the recall disclaimer + per-language blind spots as a footer
        # so users see them every time, not just on --help (WI-hular).
        print("\nCaveats (test-coverage is static analysis only)")
        print("-" * 47)
        print(_TEST_COVERAGE_RECALL_DISCLAIMER)
        per_lang = caveats["per_language"]
        # _test_coverage_caveats returns dict[str, object] (heterogeneous:
        # a disclaimer str plus this dict); per_language is the dict[str, str]
        # built there. Narrow it for the .items() iteration below.
        assert isinstance(per_lang, dict)
        if per_lang:
            print()
            print("Known per-language blind spots in the analyzed repo:")
            for _lang, msg in per_lang.items():
                print(f"  - {msg}")

    # Output summary (to stderr for JSON mode to avoid breaking JSON parsing)
    summary_file = sys.stderr if args.format == "json" else None
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "test-coverage",
        artifacts=artifacts,
        stdout_output=True,
        file=summary_file,
        cached_artifacts=cached_set,
    )
    return 0


# FFI decorator / modifier markers (WI-hadap H2). Presence of any of
# these on a dead-code-maybe candidate is a "free hit" — the candidate
# is definitionally FFI-bound, so a missing linker edge is a
# high-confidence linker gap rather than a noise false positive.
#
# Lower-cased substring fragments of decorator names. Includes:
# - Rust: #[no_mangle], #[pyo3::*], #[napi], #[wasm_bindgen]
# - Python: @ctypes.CFUNCTYPE, @cffi.ffi, @cython.cclass
# - C/C++: JNIEXPORT (declared as a macro, surfaces as modifier/decorator)
# - C#: [DllImport]
#
# Match is substring-insensitive on the decorator/modifier name string
# so pkg.attr forms like ``pyo3::pyfunction`` or ``cython.cclass``
# match on their short name prefix.
_FFI_DECORATOR_FRAGMENTS = (
    "no_mangle",
    "pyo3",
    "napi",
    "wasm_bindgen",
    "cfunctype",
    "dllimport",
    "jniexport",
    "cython",
    "cffi",
    "ctypes",
    "nativegen",
)

# Exact-match modifier strings (as emitted by language analyzers).
_FFI_MODIFIER_EXACT = frozenset({
    "extern",
    "extern \"C\"",
    "native",   # Java native methods
    "dllimport",
})


def _compute_ffi_signature_flag(node: dict) -> bool:
    """Return True if *node* has an FFI-signaling decorator or modifier.

    A dead-code-maybe candidate with an FFI signature is almost certainly a missing cross-language linker edge — it's a
    "free hit" for the prospector. The symbol declares itself as the
    boundary of a language crossing (Rust #[pyo3], Python ctypes,
    C extern "C", C# [DllImport], Java native, etc.), so if nothing
    in the static call graph reaches it, a linker hasn't closed the
    gap yet.

    Checks the candidate's ``meta.decorators`` (list of
    ``{"name": str, ...}`` dicts) and ``meta.modifiers`` or
    top-level ``modifiers`` list. Match is substring-insensitive on
    the decorator name to cover qualified forms like
    ``pyo3::pyfunction`` or ``cython.cclass``.
    """
    meta = node.get("meta") or {}

    decorators = meta.get("decorators") or []
    if isinstance(decorators, list):
        for dec in decorators:
            if isinstance(dec, dict):
                dec_name = dec.get("name", "")
            elif isinstance(dec, str):
                dec_name = dec
            else:
                dec_name = ""
            dec_lower = dec_name.lower()
            for frag in _FFI_DECORATOR_FRAGMENTS:
                if frag in dec_lower:
                    return True

    modifiers = node.get("modifiers") or meta.get("modifiers") or []
    if isinstance(modifiers, list):
        for mod in modifiers:
            if isinstance(mod, str):
                if mod in _FFI_MODIFIER_EXACT or mod.lower() == "jniexport":
                    return True

    return False


def _compute_path_shape_boost(node: dict) -> int:
    """Boost score for candidates with cross-language path/name shapes.

    Candidates in directories named api/, rpc/, proto/, ffi/, native/,
    bindings/, bridge/, or with names containing handler, _request,
    _response, serialize, to_json, from_json are more likely to be
    missing cross-language linker edges than plain internal functions.

    Returns 1 per matching signal (path or name), capped at 2.
    """
    _PATH_SEGMENTS = {
        "api", "rpc", "proto", "ffi", "native", "bindings", "bridge",
    }
    _NAME_FRAGMENTS = (
        "handler", "_request", "_response", "serialize",
        "to_json", "from_json",
    )

    boost = 0
    path = (node.get("path") or "").lower()
    name = (node.get("name") or "").lower()

    # Path segment check
    path_parts = set(path.replace("\\", "/").split("/"))
    if path_parts & _PATH_SEGMENTS:
        boost += 1

    # Name fragment check
    for frag in _NAME_FRAGMENTS:
        if frag in name:
            boost += 1
            break  # only count one name match

    return boost


class CrossLanguageHits(NamedTuple):
    """Two tallies, because a manifest is not a language (INV-hugit).

    ``code`` counts hits in files of a real other language — the only kind
    that is evidence of cross-language DISPATCH, and the only kind the
    threshold reads. ``config`` counts hits in the manifest family
    (``.json`` / ``.yaml`` / ``.yml`` / ``.toml`` / ``.xml`` / ``.html``),
    which is still computed and published per candidate but decides nothing
    on its own.
    """

    code: dict[str, int]
    config: dict[str, int]


#: Extensions the collision scan reads but which are NOT a language. A YAML
#: file naming a Python symbol is a manifest, not a dispatcher (INV-hugit).
_CONFIG_PSEUDO_LANG = "config"


def _compute_cross_language_hits(
    dead_candidates: list[dict],
    repo_root: Path,
) -> CrossLanguageHits:
    """Count cross-language string collisions for dead-code candidates.

    For each dead candidate, checks whether its symbol name appears as a
    substring in files whose language differs from the candidate's language.
    A cross-language hit is a strong signal of a missing linker edge (HTTP
    path, RPC method, MQ topic, FFI name).

    Uses a simple inverted index: collect unique candidate names, then scan
    non-binary files in the repo for occurrences.  Only counts hits in
    files whose extension maps to a different language family.

    Hits in the ``config`` pseudo-language are tallied SEPARATELY and never
    reach the demoter's threshold (INV-hugit). Counted, manifest substrings
    would drive many demotions of symbols (e.g. a private helper) with no
    cross-language dispatch story at all. The rationale in the demoter's own
    comment is DISPATCH; a manifest mentioning a symbol is not that. The
    count is kept and published rather than discarded, so a reviewer can
    still see it.

    Returns a :class:`CrossLanguageHits` of two candidate-ID → count maps.
    """
    # Map file extensions to language families (coarse grouping)
    _EXT_TO_LANG: dict[str, str] = {
        ".py": "python", ".pyi": "python",
        ".go": "go",
        ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
        ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
        ".ts": "typescript", ".tsx": "typescript",
        ".rs": "rust",
        ".rb": "ruby",
        ".c": "c", ".h": "c",
        ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
        ".cs": "csharp",
        ".swift": "swift",
        ".php": "php",
        ".scala": "scala",
        ".ex": "elixir", ".exs": "elixir",
        ".erl": "erlang",
        ".lua": "lua",
        # NOT a language — see CrossLanguageHits. These are scanned and
        # counted, but their tally is kept apart from the threshold.
        ".yaml": _CONFIG_PSEUDO_LANG, ".yml": _CONFIG_PSEUDO_LANG,
        ".json": _CONFIG_PSEUDO_LANG, ".toml": _CONFIG_PSEUDO_LANG,
        ".xml": _CONFIG_PSEUDO_LANG, ".html": _CONFIG_PSEUDO_LANG,
    }

    # Collect unique names from dead candidates, grouped by language
    name_to_candidates: dict[str, list[dict]] = {}
    for candidate in dead_candidates:
        name = candidate.get("name", "")
        # Use the short name (after last dot for methods)
        short_name = name.rsplit(".", 1)[-1] if "." in name else name
        # Skip very short names (too many false positives)
        if len(short_name) < 4:
            continue
        name_to_candidates.setdefault(short_name, []).append(candidate)

    if not name_to_candidates:
        return CrossLanguageHits({}, {})

    # Build set of names to search for
    search_names = set(name_to_candidates.keys())

    # Scan repo files for string occurrences
    hits: dict[str, int] = {}
    config_hits: dict[str, int] = {}
    try:
        for dirpath, _dirnames, filenames in os.walk(repo_root):
            rel_dir = os.path.relpath(dirpath, repo_root)
            # Skip hidden dirs, vendor, node_modules
            # (rel_dir "." is the root itself — not hidden)
            if rel_dir != "." and any(
                part.startswith(".") or part in ("vendor", "node_modules",
                    "third_party", "__pycache__")
                for part in rel_dir.split(os.sep)
            ):
                continue
            for fname in filenames:
                ext = os.path.splitext(fname)[1].lower()
                file_lang = _EXT_TO_LANG.get(ext)
                if not file_lang:
                    continue
                fpath = os.path.join(dirpath, fname)
                try:
                    content = open(fpath, encoding="utf-8", errors="ignore").read()
                except OSError:  # pragma: no cover
                    continue
                # Check each candidate name against this file
                for name in search_names:
                    if name in content:
                        for candidate in name_to_candidates[name]:
                            cand_lang = candidate.get("language", "")
                            # Only count if different language
                            if cand_lang and file_lang != cand_lang:
                                tally = (
                                    config_hits
                                    if file_lang == _CONFIG_PSEUDO_LANG
                                    else hits
                                )
                                tally[candidate["id"]] = (
                                    tally.get(candidate["id"], 0) + 1
                                )
    except OSError:  # pragma: no cover — repo_root unreadable
        pass

    return CrossLanguageHits(hits, config_hits)


#: The kinds of the dead-code candidate universe (``production_callables``),
#: also the dst kinds a value reference reaches (``value_reference_hops``).
_DEAD_CODE_CALLABLE_KINDS: Final[frozenset[str]] = frozenset({"function", "method"})


def production_callables(
    nodes: list[dict],
) -> tuple[dict[str, dict], set[str], set[str]]:
    """Classify function/method symbols for dead-code analysis (docs-prose:F4).

    Returns ``(production_symbols, test_symbols, exported_symbols)``:

    - ``production_symbols`` — non-test function/method nodes keyed by id (the
      dead-code candidate universe; ``dead = production_callables - reachable``).
    - ``test_symbols`` — function/method nodes under a test path.
    - ``exported_symbols`` — production symbols with ``supply_chain.is_exported``
      (public API, reachable by external callers outside the analysis scope —
      WI-zimum).

    A named function so the seed-cohort math in ``cmd_dead_code_maybe`` has
    a single source of truth.
    """
    production_symbols: dict[str, dict] = {}
    test_symbols: set[str] = set()
    exported_symbols: set[str] = set()
    for node in nodes:
        kind = node.get("kind", "")
        if kind not in _DEAD_CODE_CALLABLE_KINDS:
            continue
        # ADR-0031 Class-B synthetic linker stand-ins carry a truthy
        # protocol_origin (and language=None) (INV-disin). They are not real source callables
        # — they are placeholder targets synthesized by linkers — so they must
        # not enter the dead-code candidate universe. Left in, they are all but
        # certainly flagged dead because language-scoped seeds/entrypoints can never match
        # a language=None node. Keyed on protocol_origin (the canonical Class-B
        # marker, biconditional-enforced by the spec validator), NOT framework_role
        # and NOT language-is-None. (Route markers are Class B too, WI-mupal,
        # so they leave the candidate universe here: a marker is a stand-in for a
        # route, and its handler, a real callable, stays a candidate.)
        if node.get("protocol_origin"):
            continue
        path = node.get("path", "")
        if _is_test_node(path, node.get("meta")):
            test_symbols.add(node["id"])
        else:
            production_symbols[node["id"]] = node
            sc = node.get("supply_chain") or {}
            if sc.get("is_exported"):
                exported_symbols.add(node["id"])
    return production_symbols, test_symbols, exported_symbols


def value_reference_hops(
    nodes: list[dict], edges: list[dict],
) -> list[tuple[str, str]]:
    """Walk-only ``(holder, callable)`` pairs: a callable held as a VALUE.

    A function handed to other code as a value -- passed as an argument,
    stored in a dict or an object literal, given as a callback, read by name
    -- is recorded by every analyzer that sees it as a ``references`` edge
    from the code that holds it (python ``function_reference`` /
    ``ast_name_read``, js_ts ``object_field_reference`` /
    ``callback_argument_reference``, kotlin ``callable_reference``, ...), and
    never as a call: what calls it is the code it was handed to, usually
    outside the repository. A walk over call-family edges alone reads such
    a function, and everything only it calls, as dead, although deleting it
    breaks the code that holds it.

    THE RULE is the edge type and the dst's kind, not the evidence or the
    language: a ``references`` edge whose dst is a callable of the dead-code
    universe (``_DEAD_CODE_CALLABLE_KINDS``) becomes a hop from its src, so a
    REACHED holder reaches the value and an unreached holder reaches nothing.
    A ``references`` edge onto a type, a variable or an external is not a
    hop (a type reference is not a use of any callable), nor is an
    ``imports`` of a function (importing is not reading) or a
    ``module_attr_ref``. Like the construction and anchor hops these pairs
    join only the walk's own graph, after entrypoint detection: no emitted
    edge changes.
    """
    callable_ids = {
        n["id"] for n in nodes if n.get("kind") in _DEAD_CODE_CALLABLE_KINDS
    }
    return [
        (edge["src"], edge["dst"])
        for edge in edges
        if edge.get("type") == "references"
        and edge.get("src")
        and edge.get("dst") in callable_ids
    ]


def tied_overload_hops(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
) -> list[tuple[str, str]]:
    """Walk-only ``(caller, candidate)`` pairs: every overload an unresolved
    call was left tied among (ADR-0064 ruling 4).

    A call the shared resolution left among several overloads of one name
    on one type is an unresolved stub that keeps them in
    ``meta["candidates"]`` (``<key>_values`` per call site when collapsed
    sites disagree; :mod:`hypergumbo_core.candidates`). Where every
    candidate of a list is a declaration of ONE qualified name (overloads
    of one callable, the owner known), the call runs one of them, and a
    walk that asks what MAY run reaches each: read as no call, the one the
    call really runs would read dead. A list of declarations
    of different qualified names (two packages that each supply a name) is
    not a reach: which owner is meant is what was not known. Derived from
    the candidates' nodes; a cut list (``candidates_cut``) reaches the ones
    it lists. Like the other hops these pairs join only the walk's own
    graph: no emitted edge changes.
    """
    qualified = {node["id"]: node.get("qualified_name") for node in nodes}
    hops: list[tuple[str, str]] = []
    for edge in edges:
        if edge.get("is_resolved") is not False:
            continue
        meta = edge.get("meta") or {}
        sites = meta.get("candidates_values")
        for ids in sites if isinstance(sites, list) else [meta.get("candidates")]:
            if isinstance(ids, list) and of_one_callable(ids, qualified.get):
                hops.extend((edge["src"], i) for i in ids)
    return hops


def _bare_type_name(written: str | None) -> str:
    """The short name of a type as a call site or a member name writes it:
    no pointer or reference mark, no type arguments, no qualifier."""
    from .member_names import member_short_name

    head = (written or "").strip().lstrip("*&")
    for opener in "<[( ":
        head = head.split(opener, 1)[0]
    return member_short_name(head) if head else ""


def _call_fact_values(meta: dict[str, Any], key: str) -> list[Any]:
    """One call-site fact of an edge: its value, or every value where the
    call sites collapsed into the edge disagree (``<key>_values``)."""
    values = meta.get(f"{key}_values")
    return list(values) if isinstance(values, list) else [meta.get(key)]


def _takes_argument_count(node: dict[str, Any], count: Any) -> bool:
    """Whether a declaration can take ``count`` arguments. True when either
    side states nothing: only two stated facts that disagree refuse."""
    parameters = (node.get("meta") or {}).get("parameters")
    if not isinstance(count, int) or not isinstance(parameters, list):
        return True
    if not all(isinstance(parameter, dict) for parameter in parameters):
        return True
    if any(
        "..." in f"{parameter.get('name', '')}{parameter.get('type', '')}"
        or str(parameter.get("name", "")).startswith("*")
        for parameter in parameters
    ):
        return True
    required = sum(1 for parameter in parameters if not parameter.get("default"))
    return required <= count <= len(parameters)


def unresolved_call_hops(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
) -> list[tuple[str, str]]:
    """Walk-only ``(caller, callable)`` pairs: what an unresolved call may run
    (WI-foliz).

    A call the run did not bind is an edge to a stand-in. It keeps the
    callee's name and the facts read at the call site, and the run declined
    to choose among the declarations of that name: unresolved beats a guess
    (ADR-0064). The call still runs one of them, or something outside the
    tree. Read as "no call", it makes a function whose only recorded way in
    is such a call look unreached, with everything only it reaches.

    A call admits a function or method when all of these hold:

    * the same language family (``dead_code_structure.call_family``) and the same
      short name;
    * an argument count the declaration can take, where the call states one
      and the declaration states its parameters;
    * where the call states its receiver's type (``receiver_type_hint`` or
      ``qualifier``): the type is one the tree declares, and the callable is
      that type's own member if the type has a member of the name. A type
      with no such member narrows nothing, since the member may be an
      ancestor's. A type the tree does not declare admits nothing: the call
      runs code outside the tree.

    A call left tied among the overloads of ONE callable at every site it
    stands for (``candidates.every_site_tied``), with no list cut, admits
    nothing here: the first walk already reaches each of them
    (``tied_overload_hops``), and the tie says the call runs one of them, not
    a namesake elsewhere. A cut list (``candidates_cut``) does not name the
    declarations left out, which may be other callables: it admits as before.

    These pairs are for a walk that asks what MAY be reached. They are not
    evidence that any one of them is called, they join no emitted edge, and
    a common name (``get``, ``close``) admits every holder of it.
    """
    from .member_names import member_owner, member_short_name
    from .symbol_kinds import type_like_kind_names

    by_id = {node["id"]: node for node in nodes}
    qualified = {node["id"]: node.get("qualified_name") for node in nodes}
    type_kinds = type_like_kind_names()
    callables: dict[tuple[str, str], list[dict[str, Any]]] = {}
    declared_types: set[tuple[str, str]] = set()
    for node in nodes:
        if node.get("protocol_origin"):
            continue
        key = (_call_family(node.get("language")), member_short_name(node.get("name") or ""))
        if node.get("kind") in _DEAD_CODE_CALLABLE_KINDS:
            callables.setdefault(key, []).append(node)
        elif node.get("kind") in type_kinds:
            declared_types.add(key)

    call_family_types = call_family_edge_types()
    hops: list[tuple[str, str]] = []
    for edge in edges:
        if edge.get("is_resolved") is not False or edge.get("type") not in call_family_types:
            continue
        meta = edge.get("meta") or {}
        if every_site_tied(meta, qualified.get) and not any(
            _call_fact_values(meta, "candidates_cut")
        ):
            continue
        caller = by_id.get(edge.get("src", "")) or {}
        family = _call_family(meta.get("evidence_lang") or caller.get("language"))
        callee = (
            meta.get("callee_name")
            or (edge.get("dst_ref") or {}).get("name")
            or (by_id.get(edge.get("dst", "")) or {}).get("name")
            or ""
        )
        candidates = callables.get((family, member_short_name(callee)), []) if callee else []
        counts = _call_fact_values(meta, "argument_count")
        candidates = [
            node for node in candidates
            if any(_takes_argument_count(node, count) for count in counts)
        ]
        receiver_types = {
            _bare_type_name(written)
            for fact in ("receiver_type_hint", "qualifier")
            for written in _call_fact_values(meta, fact) if written
        } - {""}
        if receiver_types:
            in_tree = {name for name in receiver_types if (family, name) in declared_types}
            if not in_tree:
                continue
            own = [
                node for node in candidates
                if _bare_type_name(member_owner(node.get("name") or "")) in in_tree
            ]
            candidates = own or candidates
        hops.extend((edge["src"], node["id"]) for node in candidates)
    return hops


def call_evidence_groups(
    nodes: list[dict], edges: list[dict], callable_ids: set[str],
) -> tuple[dict[str, tuple[str, str]], set[tuple[str, str]]]:
    """Which ``(language, kind)`` groups of callables the run can see callers of.

    Returns ``(group_of, evidenced)``: each id in ``callable_ids`` (the
    view's own universe: production and test functions and methods, no
    stand-ins) mapped to its ``(language, kind)``, and the groups for which
    the run holds at least one call-family edge (``calls`` / ``instantiates``)
    landing on a member.

    That one edge is the POSITIVE evidence ``dead-code-maybe`` needs before
    it reads "no edge reaches this callable" as "nothing calls it" (WI-konil).
    An analyzer that emits no call edges onto a kind of symbol leaves every
    such symbol unreached: the instrument is absent, and its silence is not a
    finding. Only a call-family edge counts. A ``dispatches_to`` or ``wraps``
    edge shows that a linker connected a route or a decorator, not that the
    analyzer resolves call sites; a call landing on a linker stand-in or on
    another kind shows nothing about this one.

    What it does not measure: one edge clears its whole group, so an
    analyzer that resolves one call in a thousand is treated as seeing
    callers. The rule separates "no instrument" from "an instrument"; it
    does not grade the instrument.
    """
    group_of = {
        n["id"]: (n.get("language") or "", n.get("kind", ""))
        for n in nodes if n["id"] in callable_ids
    }
    call_family = call_family_edge_types()
    evidenced = {
        group_of[dst]
        for edge in edges
        if edge.get("type") in call_family
        and (dst := edge.get("dst", "")) in group_of
    }
    return group_of, evidenced


def _bfs_reachable(
    seed_ids: set[str], call_graph: dict[str, list[str]],
) -> set[str]:
    """Return all symbol ids reachable from *seed_ids* over *call_graph*."""
    reachable: set[str] = set()
    queue = list(seed_ids)
    visited: set[str] = set(seed_ids)
    while queue:
        current = queue.pop()
        reachable.add(current)
        for neighbor in call_graph.get(current, []):
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)
    return reachable


# -- repeat-finder: structural-clone / refactoring-lead detection (WI-vogij) ---

# The kinds compared whether or not they carry a complexity figure (owner
# rulings 1 and 3 on WI-gifak): a class (only Python's analyzer
# gives one a figure) and a function or method (an unmeasured one goes to the
# unknown-complexity bucket, below). Any other node is compared exactly when
# it carries a complexity figure: constructor, getter, setter, subscript,
# macro, subroutine, mixin, procedure, whatever an analyzer measures. The set
# is read from the node, not kept as one more list of callable kinds.
_ALWAYS_COMPARED_KINDS = frozenset({"class", "function", "method"})
_FUNCTION_KINDS = frozenset({"function", "method"})


def _repeat_compares(node: dict[str, Any]) -> bool:
    """Whether ``repeat-finder`` compares this node, shape or no shape.

    A synthetic linker stand-in (``protocol_origin``) is a placeholder target,
    not a real implementation, and is never compared or counted.
    """
    if node.get("protocol_origin"):
        return False
    if node.get("kind") in _ALWAYS_COMPARED_KINDS:
        return True
    return node.get("cyclomatic_complexity") is not None


class RepeatFindings(NamedTuple):
    """What :func:`_cluster_repeats` found, bucket by bucket."""

    production: list[dict[str, Any]]
    tests: list[dict[str, Any]]
    #: Function and method clusters whose complexity was not measured: not
    #: dropped as trivial, not read as complex enough for the headline.
    unknown_complexity: list[dict[str, Any]]
    #: Per ``(language, kind)``: how many compared nodes it saw and how many of
    #: them had no ``shape_id``, so were compared with nothing. Only groups
    #: with at least one; largest first. ALWAYS a list (absent != empty).
    no_shape_groups: list[dict[str, Any]]
    #: How many nodes the run compared, shape or no shape.
    considered: int
    #: Compared nodes WITH a shape but no language: a shape is comparable only
    #: within one language, so these join no cluster either.
    no_language: int


def _repeat_span_start(node: dict) -> int:
    """Best-effort start line for deterministic member ordering.

    ``span`` is always a ``{start_line, end_line}`` dict in the survey schema,
    so no non-dict guard is needed.
    """
    return (node.get("span") or {}).get("start_line") or 0


def _build_repeat_cluster(
    language: str, shape_id: str, members: list[dict], prod: list[dict]
) -> dict:
    """Assemble one structural-clone cluster record.

    All members share a ``shape_id`` and therefore an identical control-flow
    skeleton, so ``cyclomatic_complexity`` is invariant across the measured
    members (it counts only structural, name/literal-independent nodes). The
    cluster's figure is the largest among the members that carry one (so the
    order of the members never matters), and ``None`` only when none does. ``line_span`` is formatting-sensitive (blank lines, wrapped
    expressions), so the representative size is the *largest* member — the
    widest extraction scope. ``duplication_burden`` = the count of the relevant
    members (production members for a production cluster, else all members) *
    that representative size, i.e. roughly how much duplicated code a single
    extract-helper would remove.
    """
    kinds = sorted({m.get("kind") for m in members if m.get("kind")})
    cc = _cluster_complexity(members)
    rep_line_span = max((m.get("line_span") or 0) for m in members) or 1
    is_test_only = len(prod) < 2
    burden_count = len(members) if is_test_only else len(prod)
    ordered = sorted(members, key=lambda m: (m.get("path") or "", _repeat_span_start(m)))
    return {
        "shape_id": shape_id,
        "language": language,
        "kinds": kinds,
        "member_count": len(members),
        "production_member_count": len(prod),
        "cyclomatic_complexity": cc,
        "complexity_known": cc is not None,
        "line_span": rep_line_span,
        "duplication_burden": burden_count * rep_line_span,
        "is_test_only": is_test_only,
        "members": [
            {
                "id": m.get("id"),
                "name": m.get("name"),
                "kind": m.get("kind"),
                "path": m.get("path"),
                "span": m.get("span"),
                "line_span": m.get("line_span"),
            }
            for m in ordered
        ],
    }


def _cluster_complexity(members: list[dict[str, Any]]) -> Optional[int]:
    """The largest complexity figure a member carries, or ``None`` if none does."""
    figures = [m["cyclomatic_complexity"] for m in members
               if m.get("cyclomatic_complexity") is not None]
    return max(figures) if figures else None


def _no_shape_groups(compared: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per ``(language, kind)`` of the compared nodes: how many had no shape.

    A node with no ``shape_id`` is compared with nothing, so a language whose
    analyzer gives its callables no shape is invisible to the command; this is
    the count that keeps "no clusters" from reading as "no duplicates" there
    (WI-gifak). A node with no language is counted under ``None``. A node
    with a shape and no language is counted apart (``RepeatFindings.no_language``).
    """
    considered: Counter[tuple[Any, Any]] = Counter()
    no_shape: Counter[tuple[Any, Any]] = Counter()
    for node in compared:
        key = (node.get("language"), node.get("kind"))
        considered[key] += 1
        if not node.get("shape_id"):
            no_shape[key] += 1
    return [
        {"language": language, "kind": kind,
         "considered": considered[(language, kind)], "no_shape": n}
        for (language, kind), n in sorted(
            no_shape.items(),
            key=lambda item: (-item[1], item[0][0] or "", item[0][1] or ""),
        )
    ]


def _cluster_repeats(nodes: list[dict[str, Any]], min_complexity: int) -> RepeatFindings:
    """Group compared nodes into structural-clone clusters (WI-vogij, WI-gifak).

    Ranks each bucket by descending duplication burden (then ``shape_id`` for
    a stable order). Grouping is by ``(language, shape_id)``: the language key
    enforces the within-language contract (spec §6 shape_id), since shape_id
    algorithms differ per language and a hash is only comparable within one. A
    group of >=2 members is a clone cluster. Compared: what
    :func:`_repeat_compares` admits. A compared node without a shape_id joins
    no cluster and is counted in ``no_shape_groups``; one with a shape but no
    language joins none either and is counted in ``no_language``. Trivial
    clusters (complexity, :func:`_cluster_complexity`, below
    ``min_complexity``) are dropped as noise — a straight-line stub is not a
    refactoring lead. A cluster with fewer than two production (non-test)
    members is test-dominated and lands in the test bucket, whatever its
    complexity. Of the production clusters, one of functions and methods
    whose complexity no member carries is neither dropped nor headlined: it
    goes to ``unknown_complexity`` (owner ruling 3). The rest headline.
    """
    compared = [node for node in nodes if _repeat_compares(node)]
    groups: dict[tuple[str, str], list[dict]] = {}
    no_language = 0
    for node in compared:
        shape_id = node.get("shape_id")
        language = node.get("language")
        if not shape_id:
            continue
        if not language:
            no_language += 1
            continue
        groups.setdefault((language, shape_id), []).append(node)

    production: list[dict] = []
    tests: list[dict] = []
    unknown: list[dict[str, Any]] = []
    for (language, shape_id), members in groups.items():
        if len(members) < 2:
            continue
        cc = _cluster_complexity(members)
        if cc is not None and cc < min_complexity:
            continue
        prod = [m for m in members if not _is_test_node(m.get("path", ""), m.get("meta"))]
        record = _build_repeat_cluster(language, shape_id, members, prod)
        if record["is_test_only"]:
            tests.append(record)
        elif cc is None and _FUNCTION_KINDS.issuperset(record["kinds"]):
            unknown.append(record)
        else:
            production.append(record)

    for bucket in (production, tests, unknown):
        bucket.sort(key=lambda c: (-c["duplication_burden"], c["shape_id"]))
    return RepeatFindings(
        production, tests, unknown, _no_shape_groups(compared), len(compared),
        no_language,
    )


def _emit_repeat_finder_json(
    found: RepeatFindings, min_complexity: int, include_tests: bool,
    include_unknown: bool,
) -> int:
    """Emit the repeat-finder view as canonical enveloped JSON."""
    production = found.production
    clusters = (
        production
        + (found.tests if include_tests else [])
        + (found.unknown_complexity if include_unknown else [])
    )
    payload = {
        "summary": {
            "production_clusters": len(production),
            "production_clone_nodes": sum(c["production_member_count"] for c in production),
            "test_only_clusters": len(found.tests),
            "unknown_complexity_clusters": len(found.unknown_complexity),
            "not_compared_no_shape": sum(g["no_shape"] for g in found.no_shape_groups),
            "not_compared_no_language": found.no_language,
            "min_complexity": min_complexity,
            "languages": sorted({c["language"] for c in production}),
        },
        "clusters": clusters,
        # WI-gifak. ALWAYS PRESENT, empty when every compared node has a
        # shape: "nothing was missed" and "this view does not say" must read
        # apart.
        "no_shape_groups": found.no_shape_groups,
    }
    print(json.dumps(
        add_schema_envelope(
            payload, view="repeat_finder", schema_version=REPEAT_FINDER_SCHEMA_VERSION
        ),
        indent=2,
    ))
    return 0


def _print_repeat_cluster(cluster: dict) -> None:
    """Print one clone cluster as a refactoring-lead block."""
    kinds = "/".join(cluster["kinds"]) or "symbol"
    short = identity_digest(cluster["shape_id"])[:8]
    cc = cluster["cyclomatic_complexity"]
    cc_str = f"cc {cc}" if cc is not None else "cc ?"
    print(
        f"▸ {cluster['member_count']} {kinds} · shape {short}… · {cluster['language']} · "
        f"{cc_str} · ~{cluster['line_span']} LOC · burden {cluster['duplication_burden']}"
    )
    for m in cluster["members"]:
        span = m.get("span") or {}
        start = span.get("start_line", "?")
        end = span.get("end_line", "?")
        print(f"    {m.get('path')}:{start}-{end}  {m.get('name')}")
    print("  → candidate extract-helper / shared implementation")
    print()


def _print_repeat_buckets(
    found: RepeatFindings, include_tests: bool, include_unknown: bool, limit: int,
) -> None:
    """The two disclosure buckets, each shown on request or counted in a line."""
    if include_tests and found.tests:
        print(f"Test-only clone clusters ({len(found.tests)}):")
        print()
        for c in found.tests[:limit]:
            _print_repeat_cluster(c)
    elif found.tests:
        print(
            f"+ {len(found.tests)} test-only clone cluster(s) hidden "
            "(--include-tests to show)."
        )
    unknown = found.unknown_complexity
    if include_unknown and unknown:
        print(f"Clusters of unknown complexity ({len(unknown)}):")
        print()
        for c in unknown[:limit]:
            _print_repeat_cluster(c)
    elif unknown:
        print(
            f"+ {len(unknown)} function/method cluster(s) of unknown complexity "
            "hidden (--include-unknown-complexity to show)."
        )


def _print_no_shape_groups(found: RepeatFindings) -> None:
    """Always printed (WI-gifak): what the command saw and could not compare."""
    groups = found.no_shape_groups
    missed = sum(g["no_shape"] for g in groups)
    print()
    print(
        f"Not compared, no shape: {missed} of {found.considered} "
        "function(s), method(s), class(es) and other measured callables"
    )
    for g in groups:
        language = g["language"] or "(no language)"
        print(
            f"  {language} {g['kind']}: {g['no_shape']} of {g['considered']} "
            "have no shape, so no clone of them can be found"
        )
    if found.no_language:
        print(
            f"Not compared, no language: {found.no_language} with a shape but "
            "no language (a shape is compared only within one language)"
        )


def _emit_repeat_finder_text(
    found: RepeatFindings, min_complexity: int,
    include_tests: bool, include_unknown: bool, limit: int,
) -> int:
    """Emit the repeat-finder view as a human-readable refactoring-lead report."""
    print("Repeat finder — structurally-identical implementations")
    print("(same skeleton, different names/literals; within-language)")
    print()
    production = found.production
    if not production:
        print(
            f"No structural-clone clusters found (min complexity {min_complexity}; "
            "pass --min-complexity 1 to include straight-line clones)."
        )
    else:
        total_nodes = sum(c["production_member_count"] for c in production)
        suffix = f", showing top {limit}:" if len(production) > limit else ":"
        print(f"{len(production)} production clone cluster(s) ({total_nodes} nodes){suffix}")
        print()
        for c in production[:limit]:
            _print_repeat_cluster(c)
        more = len(production) - limit
        if more > 0:
            print(f"… and {more} more production cluster(s) (--format json for the full list).")
            print()
    _print_repeat_buckets(found, include_tests, include_unknown, limit)
    _print_no_shape_groups(found)
    return 0


@_restores_declaration
def cmd_repeat_finder(args: argparse.Namespace) -> int:
    """Find structurally-identical implementations — refactoring leads (WI-vogij).

    Groups nodes by ``(language, shape_id)``: a cluster of >=2 nodes is a set of
    structural clones (same control-flow / nesting skeleton, differing only in
    identifiers and literals; spec §6). This activates ``shape_id``'s one
    non-redundant capability over ``fingerprint`` (ADR-0035 §1) — clustering
    structural clones — surfacing candidate copy-paste / extract-helper
    refactoring leads. Within-language only (spec §6 shape_id; enforced by the language
    key).

    Default filtering keeps the signal dense: trivial clusters (representative
    cyclomatic_complexity below ``--min-complexity``, default 2) are dropped,
    and only production clones (>=2 production members) are the headline —
    test-only clone clusters (parametrized tests are structurally identical by
    design) are a labeled disclosure bucket, shown with ``--include-tests``.
    Production function clusters with no complexity figure form a second
    bucket, shown with ``--include-unknown-complexity``, and each run reports
    how many nodes had no shape. Clusters rank by duplication burden
    (production member count, or every member for a test-only cluster, *
    representative LOC).
    """
    repo_root = Path(args.path).resolve()
    input_path, _was_cached, _generated = _get_or_run_analysis(
        repo_root, explicit_input=args.input, show_progress=True,
        minimal=getattr(args, "minimal", False),
    )
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    min_complexity = getattr(args, "min_complexity", 2)
    include_tests = getattr(args, "include_tests", False)
    include_unknown = getattr(args, "include_unknown_complexity", False)
    limit = getattr(args, "limit", 20)
    found = _cluster_repeats(nodes, min_complexity)
    if _read_view_wants_json(args):
        return _emit_repeat_finder_json(found, min_complexity, include_tests, include_unknown)
    return _emit_repeat_finder_text(
        found, min_complexity, include_tests, include_unknown, limit
    )


# The edge types the dead-code BFS treats as conferring reachability.
#
# MODULE-LEVEL ON PURPOSE, so consumers — its closure gate
# (``test_dispatch_closure_gate``) among them — import THIS object instead of
# keeping a second copy of the literal that could silently disagree with
# it (history: INV-lalad).
# Making the drift impossible is stronger than detecting it.
#
# calls:          direct function/method calls (also covers FFI/IPC/RPC
#                 bridges via meta['bridge_kind']/['protocol'])
# dispatches_to:  interface/abstract method → concrete implementation
#                 (also covers HTTP routes via meta['dispatch_kind']='route')
# wraps:          middleware wrapper → inner handler
# instantiates:   object creation. Constructing an object makes its
#                 constructor reachable (INV-kahig). Without this type, on
#                 ``main -[instantiates]-> init -[calls]-> polish`` with
#                 seeds={main}, ``_bfs_reachable`` reaches ONLY ``main`` —
#                 both ``init`` and ``polish`` fall out as false dead code.
#
# The call-family half DERIVES from the registry (INV-lalad) rather than being
# restated here, so this set cannot silently disagree with taint's and
# verify-claims'. Local extras are UNIONED, never
# substituted — ``dispatches_to``/``wraps`` are reachability-conferring but are
# not call constructs.
_REACHABILITY_EDGE_TYPES: Final[frozenset[str]] = call_family_edge_types() | frozenset(
    {"dispatches_to", "wraps"}
)


@_restores_declaration
def cmd_dead_code_maybe(args: argparse.Namespace) -> int:
    """Find potentially dead code: production callables unreachable from seeds.

    Computes: dead = production_callables - reachable_from(seed_set)

    The seed set is selected via ``--seeds`` (default ``production``):
    - ``production``: entrypoints + exported public API (the default headline
      view; dispatch:F2).
    - ``entrypoints``: CLI mains, HTTP routes, framework hooks only (the strict
      entry-only cohort; surfaced as a disclosure bucket under the default).
    - ``tests``: test functions only.
    - ``exports``: symbols with ``is_exported=True`` (public API, WI-zimum).
    - ``all``: entrypoints + tests + exports.

    ``view_func`` framework-dispatch handlers (WI-vuton) seed every mode. Uses
    BFS over call/dispatches_to/wraps edges, from a constructed class onto
    its initializer (``construction.initializer_hops``), from a constructed
    type onto each member it contains whose ``runs_with_type`` fact says the
    language runs it on the type's values (a destructor, an operator, a
    conversion, an external trait's method;
    ``construction.runs_with_type_hops``), from a reached container onto the
    code anchored on it (``anchor_execution_edges``), from a reached holder
    onto a callable it holds as a value (``value_reference_hops``), and from
    a caller onto every overload of one callable a call was left tied among
    (``tied_overload_hops``). A member carrying ``runs_with_type`` on a
    constructed type is reached whether or not code uses it, so a dead
    ``operator=`` on a constructed class is not listed (a false all-clear);
    one on a type nothing constructs is. Unvisited
    production callables are flagged, most confident first (roots before what
    hangs off them, fewest name mentions first; ``dead_code_structure``,
    WI-jatob), each naming the roots it hangs off. Under the
    default ``production`` view the summary discloses two cohorts the headline
    folds away: ``entrypoint_only_dead`` (the strict entrypoint-only view) and
    ``test_only_reachable`` (functions reachable only once tests are seeded —
    the WI-jufih dead-code-vs-coverage contradiction).

    Each candidate additionally carries a ``reachability`` cohort (WI-jozah):
    ``test_only`` when the symbol becomes reachable once test code is seeded,
    ``unreachable`` when it does not, and ``null`` under a non-default seed mode
    where no test-seeded walk ran. ``test_only`` is the cohort with an action
    attached — the function has tests but no production caller, so its tests are
    load-bearing for nothing and a 100% coverage gate conceals the deadness.
    Carrying it per candidate makes that bucket selectable, not just countable.

    An unreached callable is reported only where the run can see callers of
    its kind in its language (``call_evidence_groups``, WI-konil). The
    unreached callables of a ``(language, kind)`` group no call edge lands on
    are withheld from ``dead_candidates`` and listed in
    ``no_call_evidence_withheld``, their groups in ``no_call_evidence_groups``
    (both always present): absence of the instrument is not evidence of no
    caller.

    An unresolved call is not read as no call (WI-foliz). A second walk also
    steps from the caller of each unresolved call onto the callables its
    facts admit (``unresolved_call_hops``). A callable still a candidate
    after every demoter, which that walk reaches, is withheld from
    ``dead_candidates`` and listed in ``unresolved_call_withheld`` (always
    present), counted in ``summary.withheld_unresolved_call``. The first
    walk's figures (``reachable_functions``, the disclosure buckets, each
    candidate's ``reachability``) do not move.

    A callable a runtime calls with no call the tree spells carries the
    symbol fact ``called_by_runtime`` (who calls it: an XPCOM refcount or
    QueryInterface member a macro made, a cycle-collection participant's
    method). Unreached, it is withheld from ``dead_candidates`` and listed in
    ``called_by_runtime_withheld`` (always present) with the fact as
    ``called_by``, counted in ``summary.withheld_called_by_runtime``.

    What only withheld code reaches (a cross-language demotion, an override
    of a reached method, a group with no call evidence, a callable a runtime
    calls) is withheld with it, listed in ``withheld_reached_from_withheld``
    with the rules it hangs from (WI-jatob).
    """
    repo_root = Path(args.path).resolve()

    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges = behavior_map.get("edges", [])
    # Identify production callable symbols (exclude test files); docs-prose:F4.
    production_symbols, test_symbols, exported_symbols = production_callables(nodes)

    if not production_symbols:
        print("No production functions found to analyze.", file=sys.stderr)
        return 0

    # Resolve the seed mode (dispatch:F2). The default is ``production``
    # (entrypoints + exported public API): seeded from entrypoints alone, most
    # callables read as dead, so the strict entrypoint-only view and
    # test-only reachability are kept as labeled disclosure buckets instead
    # (see the summary). ``--seeds`` defaults to
    # None at the argparse layer so an *omitted* flag (warn-worthy) is
    # distinguishable from an explicit ``--seeds entrypoints``.
    seeds_arg = getattr(args, "seeds", None)
    seeds_defaulted = seeds_arg is None
    seeds_mode = "production" if seeds_defaulted else seeds_arg

    # Component seed sets, composed per mode below. Computed once so the
    # disclosure buckets can re-BFS from alternate cohorts cheaply.
    entrypoint_seed_ids: set[str] = set()
    if seeds_mode in ("production", "entrypoints", "all"):
        from .entrypoints import apply_rank_floor, detect_entrypoint_candidates
        from .ir import Edge, Span, Symbol

        # Convert dict nodes/edges to IR objects for entrypoint detection
        ir_nodes = []
        for n in nodes:
            span_data = n.get("span") or {}
            sym = Symbol(
                id=n["id"],
                name=n.get("name", ""),
                kind=n.get("kind", ""),
                language=n.get("language", ""),
                # ADR-0031 Class B: a route marker's host language is here
                # (WI-mupal). Entrypoint detection ranks by
                # Symbol.host_language, and the rank floor keys on that
                # ranking, so dropping it would change which seeds survive.
                discovery_language=n.get("discovery_language"),
                protocol_origin=n.get("protocol_origin"),
                path=n.get("path", ""),
                span=Span(
                    start_line=span_data.get("start_line", 0),
                    end_line=span_data.get("end_line", 0),
                    start_col=span_data.get("start_col", 0),
                    end_col=span_data.get("end_col", 0),
                ),
                meta=n.get("meta"),
            )
            ir_nodes.append(sym)

        # This path reconstructs Edges from a previously-saved behavior map,
        # and ``Edge.from_dict`` is the one deserializer (WI-higap) — it
        # carries the sentinel fallback for legacy origin fields AND reads
        # back ``meta`` (and with it ``evidence_type``, which serialises
        # there), ``is_resolved``, ``dst_ref`` and ``confidence_source``. A
        # hand-built Edge would make every reconstructed edge claim the
        # ``ast_call_direct`` inference pathway it was never told (INV-nudoj).
        ir_edges = [Edge.from_dict(e) for e in edges]

        # WI-mitoj: every entry above the rank floor seeds, not the capped
        # overview -- the cap sizes a display list, and an entry it leaves
        # out would turn its whole call tree into dead-code candidates
        # decided by the rank order among equals.
        min_conf = getattr(args, "min_confidence", 0.0)
        for ep in apply_rank_floor(detect_entrypoint_candidates(
            ir_nodes, ir_edges, repo_root=repo_root,
        )):
            # ADR-0039 ruling 3: --min-confidence on entrypoint seeds is a
            # prominence filter, so it keys on rank_score, matching the entrypoint list's own ordering.
            if ep.rank_score >= min_conf:
                entrypoint_seed_ids.add(ep.symbol_id)

    # usage_contexts cross-reference (WI-vuton heuristic 2). A symbol that
    # appears as a callable-position (``view_func``) in a usage_context
    # is reached via the framework dispatcher even when no static call
    # edge exists. Route handlers, message-queue handlers, decorator-
    # registered callbacks etc. all surface here; without this seed, they
    # would be the largest false-positive class in the dead-code-maybe
    # report. Only ``view_func`` (and other future
    # callable-position kinds) seed the BFS — pure name references
    # (``arg_value``) do not represent dispatch sites and should NOT
    # produce reachability claims. Seeded in every mode.
    _CALLABLE_POSITIONS = frozenset({"view_func"})
    view_func_seed_ids: set[str] = set()
    for uc in behavior_map.get("usage_contexts", []) or []:
        if uc.get("position") not in _CALLABLE_POSITIONS:
            continue
        ref = uc.get("symbol_ref")
        if ref and ref in production_symbols:
            view_func_seed_ids.add(ref)

    # Compose the active seed set for the resolved mode.
    seed_ids: set[str] = set(view_func_seed_ids)
    if seeds_mode in ("production", "entrypoints", "all"):
        seed_ids |= entrypoint_seed_ids
    if seeds_mode in ("production", "exports", "all"):
        seed_ids |= exported_symbols
    if seeds_mode in ("tests", "all"):
        seed_ids |= test_symbols

    # BFS from seeds through call-flow edges.
    call_graph: dict[str, list[str]] = {}
    for edge in edges:
        if edge.get("type") in _REACHABILITY_EDGE_TYPES:
            src = edge.get("src", "")
            dst = edge.get("dst", "")
            if src and dst:
                call_graph.setdefault(src, []).append(dst)

    # A construction edge that lands on a CLASS must still reach the code
    # that runs on construction (INV-rolok). Applied to the walk's own graph,
    # after seed detection, so no emitted edge and no other consumer moves.
    for _owner, _init in _construction_initializer_edges(nodes, edges):
        call_graph.setdefault(_owner, []).append(_init)
    # And a constructed type reaches the members the language runs on its
    # values with no call naming them (a destructor, an operator, a
    # conversion, an external trait's method: ``runs_with_type``), walk-only
    # as well. A dead one of those on a constructed type is not listed.
    for _owner, _member in runs_with_type_hops(nodes, edges):
        call_graph.setdefault(_owner, []).append(_member)
    # And code anchored on a file or class runs when its container does
    # (anchor_execution's contract; WI-fakuh), walk-only like the edges above.
    from .anchor_execution import anchor_execution_edges

    for _container, _anchor in anchor_execution_edges(nodes, edges):
        call_graph.setdefault(_container, []).append(_anchor)
    # And a callable that reached code holds as a value (an argument, a dict
    # or object-literal entry, a callback) is not dead, walk-only as well.
    for _holder, _value in value_reference_hops(nodes, edges):
        call_graph.setdefault(_holder, []).append(_value)
    # And a call left tied among the overloads of one callable runs one of
    # them (ADR-0064 ruling 4), walk-only as well.
    for _caller, _candidate in tied_overload_hops(nodes, edges):
        call_graph.setdefault(_caller, []).append(_candidate)

    reachable = _bfs_reachable(seed_ids, call_graph)

    # The second walk (WI-foliz): the same graph, plus a step from the caller
    # of every unresolved call onto the callables its facts admit. What only
    # this walk reaches is listed apart below, never as a dead candidate.
    # ``reachable`` and every figure derived from it stay the first walk's.
    may_call_graph = {src: list(dsts) for src, dsts in call_graph.items()}
    for _caller, _callable in unresolved_call_hops(nodes, edges):
        may_call_graph.setdefault(_caller, []).append(_callable)
    may_reach = _bfs_reachable(seed_ids, may_call_graph)

    # dispatch:F2 disclosure buckets (computed for the production headline
    # view). ``entrypoint_only_dead`` exposes the strict entrypoint-only
    # cohort; ``test_only_reachable`` names production
    # functions dead under the production seeds yet reachable once test code is
    # also seeded — the WI-jufih dead-code-vs-coverage contradiction, disclosed
    # rather than silently absorbed.
    production_keys = set(production_symbols)
    entrypoint_only_dead: int | None = None
    test_only_reachable: int | None = None
    # The IDENTITIES, not only the count (WI-jozah): "reachable only from
    # tests" means the function has tests but no production caller, so the
    # tests are load-bearing for nothing and a 100% coverage gate is actively
    # concealing the deadness — the highest-value cohort in the report, which
    # a consumer must be able to filter, not just count. ``None`` rather
    # than an empty set under non-default seed modes, because "the test-seeded
    # walk did not run" and "it ran and found nobody" are different facts.
    test_only_ids: set[str] | None = None
    if seeds_mode == "production":
        reachable_entrypoint_only = _bfs_reachable(
            entrypoint_seed_ids | view_func_seed_ids, call_graph,
        )
        entrypoint_only_dead = len(production_keys - reachable_entrypoint_only)
        reachable_with_tests = _bfs_reachable(seed_ids | test_symbols, call_graph)
        test_only_ids = (reachable_with_tests - reachable) & production_keys
        test_only_reachable = len(test_only_ids)

    # Dead candidates = production symbols NOT reachable, in the groups the
    # run can see callers of (WI-konil). The rest of the unreached are
    # withheld and listed apart.
    group_of, evidenced_groups = call_evidence_groups(
        nodes, edges, production_keys | test_symbols,
    )
    withheld_no_evidence: list[dict[str, Any]] = []
    withheld_called_by_runtime: list[dict[str, Any]] = []
    dead_candidates = []
    exclude_annotated = getattr(args, "exclude_annotated", False)
    exclude_exports = getattr(args, "exclude_exports", False)

    # Propagate class-level annotations to contained methods (WI-rumij).
    # Spring frameworks typically annotate the controller class (@Controller,
    # @RestController, @Service) without re-annotating each handler method,
    # so methods report no annotations and slip past --exclude-annotated.
    # Build a class-meta-index keyed by class symbol ID, then for each
    # method, also check its containing class's meta when the method's own
    # meta is empty.
    from .symbol_kinds import type_like_kind_names

    class_meta_by_id: dict[str, dict] = {}
    class_language_by_id: dict[str, Any] = {}
    for node in nodes:
        if node.get("kind") in type_like_kind_names():
            class_meta_by_id[node["id"]] = node.get("meta") or {}
            class_language_by_id[node["id"]] = node.get("language")
    method_to_class: dict[str, str] = {}
    for edge in edges:
        if edge.get("type") == "contains":
            src = edge.get("src", "")
            dst = edge.get("dst", "")
            if src in class_meta_by_id and dst:
                method_to_class[dst] = src

    from .language_attributes import signalling_decorators

    def _has_annotation_signal(meta: dict, language: Any, on_type: bool = False) -> bool:
        # A language's own attribute (Swift's ``@available``,
        # ``@usableFromInline``) registers nothing: not a signal. On the
        # containing type, only one handing EVERY member to a runtime is.
        decorators = signalling_decorators(
            language, meta.get("decorators") or [], on_type=on_type,
        )
        return bool(decorators or meta.get("annotations") or meta.get("concepts"))

    for sym_id, node in production_symbols.items():
        if sym_id not in reachable:
            # Symbols in generated files are never actionable dead-code
            # targets — you regenerate them, not delete them manually
            # (WI-jifup). Unconditional drop (no opt-in flag) because there
            # is no use case in which the user wants "dead generated code"
            # surfaced. The ranking-side centrality penalty for generated
            # files (WI-tizij / WI-vubad) does not help here, because
            # dead-code-maybe does not use centrality at all.
            sc = node.get("supply_chain") or {}
            if sc.get("is_generated_file"):
                continue
            # --exclude-annotated: skip candidates with decorators,
            # annotations, or framework concepts (these are likely
            # framework-registered callbacks, not linker gaps).
            if exclude_annotated:
                meta = node.get("meta") or {}
                if _has_annotation_signal(meta, node.get("language")):
                    continue
                # Check containing class's annotations too (WI-rumij)
                parent_class_id = method_to_class.get(sym_id)
                if parent_class_id is not None:
                    parent_meta = class_meta_by_id.get(parent_class_id, {})
                    if _has_annotation_signal(
                        parent_meta, class_language_by_id.get(parent_class_id),
                        on_type=True,
                    ):
                        continue
            # Skip candidates that are part of the repo's public API
            # (WI-zafab filter 3) (Symbol.is_exported=True). Exported
            # symbols are reachable by external callers outside the
            # analysis scope — an unreached exported symbol is a
            # definitional false positive for the linker-gap bucket.
            if exclude_exports:
                sc = node.get("supply_chain") or {}
                if sc.get("is_exported"):
                    continue
            # A callable a runtime calls with no call the tree spells (the
            # symbol fact ``called_by_runtime``: an XPCOM refcount or
            # QueryInterface member a macro made, called by smart pointers
            # and XPCOM; a cycle-collection participant's method, called by
            # the collector) is withheld with the fact as its reason: its
            # caller is outside the tree, never a sign it is dead.
            if (node.get("meta") or {}).get("called_by_runtime"):
                withheld_called_by_runtime.append(node)
                continue
            if group_of[sym_id] not in evidenced_groups:
                withheld_no_evidence.append(node)
                continue
            dead_candidates.append(node)

    # WI-vuton heuristic 1: polymorphic dispatch demotion. A method
    # ``Sub.foo`` with zero in-edges in the static call graph is almost
    # certainly reached via virtual dispatch whenever a base-class method
    # ``Base.foo`` IS reachable — callers go through the base statically
    # and the runtime picks the override. Without this, every override of a
    # reachable interface method (the most architecturally important
    # code) would be flagged dead.
    #
    # Implementation: walk ``extends`` / ``inherits`` / ``implements``
    # edges to find each class's transitive ancestors; for each dead
    # method, look for a same-named (last-segment match) method on any
    # ancestor class that IS reachable. The last-segment match is
    # agnostic of the analyzer's qualified-name convention (e.g.
    # ``Cache.delete`` → ``delete``).
    # The edge family is resolved from the registry rather than re-listed
    # here (INV-nosoz), which also covers the Ruby-mixin half of
    # ``includes`` — so a method inherited via ``include SomeModule`` is not
    # reported dead.
    extends_graph: dict[str, set[str]] = {}
    for edge in edges:
        if is_inheritance_edge_record(edge):
            esrc = edge.get("src", "")
            edst = edge.get("dst", "")
            if esrc and edst:
                extends_graph.setdefault(esrc, set()).add(edst)

    class_to_methods: dict[str, list[dict]] = {}
    for edge in edges:
        if edge.get("type") != "contains":
            continue
        csrc = edge.get("src", "")
        cdst = edge.get("dst", "")
        if csrc not in class_meta_by_id or not cdst:
            continue
        method_node = production_symbols.get(cdst)
        if method_node is None or method_node.get("kind") != "method":
            continue
        class_to_methods.setdefault(csrc, []).append(method_node)

    def _ancestors_of(class_id: str) -> set[str]:
        seen: set[str] = set()
        stack = [class_id]
        while stack:
            cur = stack.pop()
            for parent in extends_graph.get(cur, ()):
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return seen

    def _method_basename(name: str) -> str:
        # Handle Ruby's ``Class#method`` separator (WI-kilal) in addition to
        # Python/Java/JS's ``Class.method``. Cross-language analyzers use
        # different conventions: Python ``ClassA.foo``, Ruby
        # ``ClassA#foo``. Strip whichever separator appears last in the
        # qualified name so the heuristic can match same-named methods
        # across an inheritance chain regardless of language.
        if not name:  # pragma: no cover - defensive: production callable Symbols always carry a non-empty name (matches the same guard at the caller a few lines below)
            return ""
        last_sep = max(name.rfind("."), name.rfind("#"))
        return name[last_sep + 1:] if last_sep >= 0 else name

    dispatch_inherited_ids: set[str] = set()
    for node in dead_candidates:
        if node.get("kind") != "method":
            continue
        class_id = method_to_class.get(node["id"])
        if not class_id:
            continue
        method_name = _method_basename(node.get("name", ""))
        if not method_name:  # pragma: no cover
            # Defensive guard: production callable Symbols always carry a
            # non-empty name (Span+name are required at construction).
            continue
        for ancestor_id in _ancestors_of(class_id):
            matched = False
            for ancestor_method in class_to_methods.get(ancestor_id, ()):
                if (
                    _method_basename(ancestor_method.get("name", "")) == method_name
                    and ancestor_method["id"] in reachable
                ):
                    dispatch_inherited_ids.add(node["id"])
                    matched = True
                    break
            if matched:
                break

    if dispatch_inherited_ids:
        dead_candidates = [
            n for n in dead_candidates if n["id"] not in dispatch_inherited_ids
        ]

    # Cross-language string collision: check if dead candidate names
    # appear as substrings in files of a different language.  A hit is
    # a near-certain signal of a missing cross-language reference
    # (HTTP path, RPC method, MQ topic, FFI name).
    cross_lang_hits: dict[str, int] = {}
    config_name_hits: dict[str, int] = {}
    if dead_candidates:
        cross_lang_hits, config_name_hits = _compute_cross_language_hits(
            dead_candidates, repo_root,
        )

    # dispatch:F7 (WI-gavub): consume cross_language_hits as a false-positive
    # DEMOTER, not merely a rank signal. A candidate whose name appears as a
    # string in >= ``--cross-lang-threshold`` other-language files is
    # near-certainly reached via a cross-language path the static call graph
    # misses (framework dispatch like Lit's ``*.render``, an HTTP route, an RPC
    # method, an FFI name) — i.e. NOT dead. The threshold stays > 1 so a single
    # coincidental hit does not exclude (some genuine dead code has low CLH); a
    # threshold <= 0 disables the demoter. Mirrors the dispatch_inherited_ids
    # demoter above (a hard exclusion: no per-candidate dead-confidence score
    # exists to demote proportionally yet).
    #
    # The threshold reads ONLY hits in files of a real other language: a
    # manifest substring is not dispatch evidence (INV-hugit). And the
    # demotions are RECORDED rather than dropped — a hard exclusion that
    # published only a count would leave a wrongly-demoted candidate
    # unreviewable, which is the fail-open direction for a demoter.
    cross_lang_threshold = getattr(args, "cross_lang_threshold", 3)
    cross_lang_demoted_ids: set[str] = set()
    cross_lang_demoted: list[dict[str, Any]] = []
    if cross_lang_threshold > 0:
        cross_lang_demoted = [
            n for n in dead_candidates
            if cross_lang_hits.get(n["id"], 0) >= cross_lang_threshold
        ]
        cross_lang_demoted_ids = {n["id"] for n in cross_lang_demoted}
        if cross_lang_demoted_ids:
            dead_candidates = [
                n for n in dead_candidates
                if n["id"] not in cross_lang_demoted_ids
            ]

    # What only withheld code reaches goes with it (owner ruling on WI-jatob).
    # A candidate the walk from the withheld callables reaches (a
    # cross-language demotion, an override of a reached method, a group with
    # no call evidence, a callable a runtime calls) has no way in but through
    # them: their reasoning
    # covers it, as the second walk's does for code below an unresolved
    # call. Listed apart with the reasons it hangs from, never dropped.
    withheld_by_reason = {
        "cross_language": cross_lang_demoted_ids,
        "dispatch_inherited": dispatch_inherited_ids,
        "no_call_evidence": {n["id"] for n in withheld_no_evidence},
        "called_by_runtime": {n["id"] for n in withheld_called_by_runtime},
    }
    through: dict[str, list[str]] = {}
    for reason, withheld_ids in sorted(withheld_by_reason.items()):
        for reached_id in _bfs_reachable(withheld_ids, call_graph):
            through.setdefault(reached_id, []).append(reason)
    withheld_from_withheld = [n for n in dead_candidates if n["id"] in through]
    dead_candidates = [n for n in dead_candidates if n["id"] not in through]

    # Path/name shape boost: candidates in cross-language directories
    # (api/, rpc/, proto/, ffi/, native/, bindings/, bridge/) or with
    # cross-language naming conventions (handler, _request, _response,
    # serialize, to_json, from_json) are more likely to be missing linker edges.
    shape_boosts: dict[str, int] = {}
    ffi_flags: dict[str, bool] = {}
    for node in dead_candidates:
        boost = _compute_path_shape_boost(node)
        if boost > 0:
            shape_boosts[node["id"]] = boost
        # FFI signature auto-flag (WI-hadap H2). An FFI-shaped candidate
        # is a "free hit" — definitional cross-language boundary.
        if _compute_ffi_signature_flag(node):
            ffi_flags[node["id"]] = True

    # FFI-flagged candidates add to the cross-language signal; ties are
    # ordered fewest signals first, so among otherwise-equal candidates
    # they come last.
    _FFI_RANK_BOOST = 10

    # WI-foliz, after every demoter above so that none of their buckets
    # moves: of what is still a candidate, the callables the second walk
    # reaches are listed apart. Reached once an unresolved call is read as a
    # call that may run what its facts admit is not known to be called, and
    # is not evidence of no caller either.
    withheld_unresolved_call = [n for n in dead_candidates if n["id"] in may_reach]
    dead_candidates = [n for n in dead_candidates if n["id"] not in may_reach]

    # The list stays whole and is shown most confident first
    # (dead_code_structure; owner ruling on WI-jatob). Ties fall to the signals of a
    # missed cross-language edge, fewest first, then the larger function.
    hangs_off = candidate_roots(call_graph, {n["id"] for n in dead_candidates})
    mentions = name_mentions(dead_candidates, nodes, repo_root)
    dead_candidates.sort(
        key=lambda n: (
            cross_lang_hits.get(n["id"], 0)
            + shape_boosts.get(n["id"], 0)
            + (_FFI_RANK_BOOST if ffi_flags.get(n["id"]) else 0),
            config_name_hits.get(n["id"], 0),
            -(n.get("line_span") or 1),
            n["id"],
        ),
    )
    by_candidate_id = {n["id"]: n for n in dead_candidates}
    dead_candidates = [
        by_candidate_id[r["id"]] for r in confidence_order([
            {"id": n["id"], "hangs_off": hangs_off[n["id"]],
             "name_mentions": mentions[n["id"]]}
            for n in dead_candidates
        ])
    ]

    def _reachability_of(symbol_id: str) -> str | None:
        """Which cohort a dead candidate is in — the per-item label (WI-jozah).

        BINARY (``test_only`` / ``unreachable``). A dead candidate is by
        definition unreachable from the PRODUCTION seeds, and those are a
        superset of the entrypoint seeds — so every dead candidate is
        entrypoint-only-dead by construction and an ``entrypoint_only`` label
        would partition nothing. ``entrypoint_only_dead`` stays a summary count
        of a different, larger cohort.

        ``None`` under non-default seed modes: no test-seeded walk ran, so the
        cohort is unknown rather than ``unreachable``. Defaulting there would
        assert a fact the tool did not compute, which is the shape of the defect
        this label exists to fix.
        """
        if test_only_ids is None:
            return None
        return "test_only" if symbol_id in test_only_ids else "unreachable"

    # The groups behind the withheld candidates: how many production
    # callables each has, and how many of them are withheld. Largest first.
    withheld_per_group = Counter(group_of[n["id"]] for n in withheld_no_evidence)
    callables_per_group = Counter(group_of[sym_id] for sym_id in production_symbols)
    no_evidence_groups = [
        {
            "language": language, "kind": kind,
            "callables": callables_per_group[(language, kind)],
            "withheld": withheld,
        }
        for (language, kind), withheld in sorted(
            withheld_per_group.items(), key=lambda item: (-item[1], item[0]),
        )
    ]

    # Summary stats
    total_production = len(production_symbols)
    total_reachable = len(reachable & set(production_symbols.keys()))
    total_dead = len(dead_candidates)
    total_entrypoints = len(seed_ids)

    if seeds_defaulted:
        print(
            "note: defaulting to --seeds production (entrypoints + exported "
            "public API; dispatch:F2). Use --seeds entrypoints for the strict "
            "entry-only view or --seeds all to also seed tests; the summary's "
            "entrypoint_only_dead / test_only_reachable buckets disclose both "
            "cohorts the default folds away.",
            file=sys.stderr,
        )

    if args.format == "json":
        output = {
            "summary": {
                "total_production_functions": total_production,
                "reachable_functions": total_reachable,
                "dead_candidates": total_dead,
                "seed_count": total_entrypoints,
                "seeds_mode": seeds_mode,
                "seeds_defaulted": seeds_defaulted,
                "dead_percent": round(total_dead / max(total_production, 1) * 100, 1),
                # dispatch:F2 disclosure buckets (non-null only in the
                # production headline view): the strict entrypoint-only dead
                # count, and production functions reachable only once tests are
                # seeded (WI-jufih). null under explicit non-default modes.
                "entrypoint_only_dead": entrypoint_only_dead,
                "test_only_reachable": test_only_reachable,
                # The SAME cohort counted over the emitted candidate list
                # rather than over all production symbols (WI-jozah). The two differ
                # and the difference is not an error — ``dead_candidates`` has
                # the FP demoters applied (generated files, cross-language name
                # hits, virtual-dispatch overrides, --exclude-* filters, no call
                # evidence, reached only from withheld code or through an
                # unresolved call), so a
                # test-only symbol can be demoted out of the list while still
                # counting toward ``test_only_reachable``.
                #
                # Both numbers are published because a consumer summing the
                # per-item labels gets the second and would otherwise read the
                # first as a contradiction. Two denominators, each stated, is
                # the L60 discipline — the failure mode is publishing one number
                # and letting the reader guess its scope. (A small fixture where
                # no demoter fires shows the two as equal.)
                "test_only_reachable_candidates": (
                    None if test_only_ids is None
                    else sum(
                        1 for n in dead_candidates if n["id"] in test_only_ids
                    )
                ),
                # How many symbols entered the reachable set via
                # framework-dispatch usage_contexts (view_func position) and
                # how many methods were demoted from dead via inheritance-
                # based virtual-dispatch reasoning. Surfaces the FP-class
                # corrections so consumers can audit them (WI-vuton).
                "demoted_view_func": len(view_func_seed_ids),
                "demoted_dispatch_inherited": len(dispatch_inherited_ids),
                # dispatch:F7 (WI-gavub): candidates excluded because their name
                # appears in >= cross_lang_threshold other-language files
                # (cross-language dispatch / missing-edge false positives).
                "demoted_cross_language": len(cross_lang_demoted_ids),
                # WI-konil: unreached callables NOT reported because no call
                # edge lands on any callable of their language and kind in
                # this run. Not in dead_candidates or dead_percent.
                "withheld_no_call_evidence": len(withheld_no_evidence),
                "withheld_called_by_runtime": len(withheld_called_by_runtime),
                # WI-foliz: unreached callables NOT reported because a walk
                # that reads each unresolved call as a call of what its
                # facts admit does reach them. Not in dead_candidates or
                # dead_percent.
                "withheld_unresolved_call": len(withheld_unresolved_call),
                # WI-jatob: candidates no other candidate alone calls, and
                # unreached callables withheld because only withheld code
                # reaches them (not in dead_candidates or dead_percent).
                "candidate_roots": sum(
                    1 for n in dead_candidates if not hangs_off[n["id"]]
                ),
                "withheld_reached_from_withheld": len(withheld_from_withheld),
            },
            "dead_candidates": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                    "cross_language_hits": cross_lang_hits.get(n["id"], 0),
                    # Manifest substrings, kept and published but unable to
                    # demote on their own (INV-hugit).
                    "config_name_hits": config_name_hits.get(n["id"], 0),
                    "path_shape_boost": shape_boosts.get(n["id"], 0),
                    "ffi_signature": ffi_flags.get(n["id"], False),
                    # The cohort the summary counts, attached to the record
                    # so it can be selected on (WI-jozah).
                    "reachability": _reachability_of(n["id"]),
                    # WI-jatob: the roots it hangs off ([] for a root), and
                    # how often its name is written elsewhere (never demotes;
                    # null where the count was not taken).
                    "hangs_off": hangs_off[n["id"]],
                    "name_mentions": mentions[n["id"]],
                }
                for n in dead_candidates
            ],
            # The demoter's residue (INV-hugit), disclosed rather than
            # silently dropped — the treatment ``entrypoint_only_dead`` and
            # ``test_only_reachable_candidates`` already get. ALWAYS PRESENT,
            # empty when nothing was demoted: a reader must be able to tell
            # "the demoter ran and took nothing" from "this build has no such
            # bucket", which is this project's absent-versus-empty rule.
            "cross_language_demoted": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "id": n["id"],
                    "cross_language_hits": cross_lang_hits.get(n["id"], 0),
                    "config_name_hits": config_name_hits.get(n["id"], 0),
                }
                for n in cross_lang_demoted
            ],
            # WI-konil. ALWAYS PRESENT, empty when every unreached callable
            # sits in a group the run can see callers of: "nothing was
            # withheld" and "this build has no such rule" must read apart.
            "no_call_evidence_groups": no_evidence_groups,
            "no_call_evidence_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                }
                for n in withheld_no_evidence
            ],
            # ALWAYS PRESENT, empty when no unreached callable carries the
            # ``called_by_runtime`` fact; ``called_by`` is its reason.
            "called_by_runtime_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                    "called_by": n["meta"]["called_by_runtime"],
                }
                for n in withheld_called_by_runtime
            ],
            # WI-foliz. ALWAYS PRESENT, empty when no unreached callable is
            # reached through an unresolved call: "nothing was withheld" and
            # "this build has no such rule" must read apart.
            "unresolved_call_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                }
                for n in withheld_unresolved_call
            ],
            # WI-jatob. ALWAYS PRESENT, empty when no candidate is reached
            # only through withheld code; ``through`` names the withholding
            # rules whose callables reach it.
            "withheld_reached_from_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                    "through": through[n["id"]],
                }
                for n in withheld_from_withheld
            ],
        }
        print(json.dumps(
            add_schema_envelope(
                output, view="dead_code_maybe",
                schema_version=DEAD_CODE_MAYBE_SCHEMA_VERSION,
            ),
            indent=2,
        ))
    else:
        # Text format
        print(f"Dead Code Analysis (seeds: {seeds_mode})")
        print(f"{'=' * 50}")
        print(f"Production functions: {total_production}")
        print(f"Entrypoints/seeds:    {total_entrypoints}")
        print(f"Reachable:            {total_reachable}")
        print(f"Potentially dead:     {total_dead} "
              f"({total_dead / max(total_production, 1) * 100:.1f}%)")
        if seeds_mode == "production":
            # dispatch:F2 disclosure buckets.
            print(f"  entrypoint-only view would flag: {entrypoint_only_dead}")
            print(f"  reachable only from tests:       {test_only_reachable}")
        # The demoter's residue is disclosed in the text view too (INV-hugit),
        # and unconditionally — a reader of the default output must be able to
        # tell "nothing was demoted" from "this view does not say".
        print(f"  withheld by cross-language hits: "
              f"{len(cross_lang_demoted)}"
              f"{' (--cross-lang-threshold 0 to see them)' if cross_lang_demoted else ''}")
        # WI-konil, unconditionally for the same reason: a reader must be
        # able to tell "nothing was withheld" from "this view does not say".
        print(f"  withheld, no call evidence:      {len(withheld_no_evidence)}")
        print(f"  withheld, called by a runtime:   {len(withheld_called_by_runtime)}")
        for called_by, count in sorted(Counter(
            n["meta"]["called_by_runtime"] for n in withheld_called_by_runtime
        ).items()):
            print(f"    {called_by}: {count}")
        for group in no_evidence_groups:
            print(
                f"    {group['language']} {group['kind']}: {group['withheld']} of "
                f"{group['callables']} unreached, not reported: no call edge "
                f"lands on any {group['language']} {group['kind']} in this run"
            )
        # WI-foliz, unconditionally for the same reason.
        print(
            "  withheld, reached only through an unresolved call: "
            f"{len(withheld_unresolved_call)}"
        )
        print(
            "  withheld, reached only from withheld code: "
            f"{len(withheld_from_withheld)}"
        )
        print()

        if dead_candidates:
            print(
                "Potentially dead functions, most confident first; under each, "
                "what only it reaches:"
            )
            print(f"{'─' * 70}")

            def _line(n: dict[str, Any], indent: str, width: int) -> str:
                count = mentions[n["id"]]
                # The cohort on the line itself (WI-jozah). A disclosure that
                # exists only under --json is half shipped, and "test-only" is
                # the annotation with an action attached — it says the function
                # has tests and no production caller.
                cohort = (
                    "  [test-only]"
                    if _reachability_of(n["id"]) == "test_only" else ""
                )
                return (
                    f"{indent}{n.get('name', '?'):<{width}} {n.get('path', '?'):<30} "
                    f"{n.get('line_span') or '?':>5} LOC  "
                    f"named elsewhere {'?' if count is None else count}{cohort}"
                )

            roots = [n for n in dead_candidates if not hangs_off[n["id"]]]
            root_position = {n["id"]: i for i, n in enumerate(roots)}
            below: dict[str, list[dict[str, Any]]] = {}
            for n in dead_candidates:
                if hangs_off[n["id"]]:
                    first = min(hangs_off[n["id"]], key=root_position.__getitem__)
                    below.setdefault(first, []).append(n)
            for root in roots[:50]:
                print(_line(root, "  ", 30))
                members = below.get(root["id"], [])
                for n in members[:5]:
                    print(_line(n, "      ", 26))
                if len(members) > 5:  # pragma: no cover
                    print(f"      ... and {len(members) - 5} more")

            if len(roots) > 50:  # pragma: no cover
                print(f"  ... and {len(roots) - 50} more roots")
        else:
            print("No potentially dead functions found.")

    return 0


def _positive_token_budget(raw: str) -> int:
    """argparse type for --tokens: require a positive integer.

    Without it, ``-t 0`` would silently be treated as "no budget" and
    produce the default 8000-token sketch, and negative values would produce
    a header-only output with exit code 0. Both are configuration errors
    and fail fast with a clear message (WI-pokor).
    """
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            f"token budget must be a positive integer, got {raw!r}"
        ) from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(
            f"token budget must be a positive integer, got {value}"
        )
    return value


def _positive_result_limit(raw: str) -> int:
    """argparse type for a result-count ``--limit``: require a positive integer.

    Without it, ``search --limit -5`` would be silently interpreted as Python
    tail-drop slicing (``matches[:-5]``), and ``--limit 0`` would fall through
    the falsy guard and be treated as "no limit". Both are configuration
    errors — a result limit must be >= 1 — and fail fast with a clear message
    (INV-toniv).
    """
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            f"--limit must be a positive integer, got {raw!r}"
        ) from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(
            f"--limit must be a positive integer, got {value}"
        )
    return value


def _positive_int_arg(label: str):
    """argparse ``type=`` factory: require a positive integer (>= 1) for ``label``.

    Rejects e.g. ``compact --max-symbols 0`` / negative, which would otherwise
    produce a degenerate view; fails fast with rc=2 (WI-vusaf).
    """
    def _parse(raw: str) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(
                f"{label} must be a positive integer, got {raw!r}"
            ) from exc
        if value < 1:
            raise argparse.ArgumentTypeError(
                f"{label} must be a positive integer (>= 1), got {value}"
            )
        return value
    return _parse


def _nonneg_int_arg(label: str):
    """argparse ``type=`` factory: require a non-negative integer (>= 0) for ``label``."""
    def _parse(raw: str) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(
                f"{label} must be a non-negative integer, got {raw!r}"
            ) from exc
        if value < 0:
            raise argparse.ArgumentTypeError(
                f"{label} must be a non-negative integer (>= 0), got {value}"
            )
        return value
    return _parse


def _trace_deps_arg(raw: str) -> "TraceDeps":
    """argparse ``type=`` for ``--trace-deps``: ``all``, ``none`` or ``a,b``."""
    from .discovery import TraceDeps

    try:
        return TraceDeps.parse(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--trace-deps {exc}") from exc


def _add_trace_deps_argument(parser: argparse.ArgumentParser) -> None:
    """``--trace-deps`` on every command that can run an analysis.

    ADR-0004 §"Installed dependency source": installed dependency source
    (Mix ``deps/``, ``node_modules/``, a virtualenv, a package-manager
    ``vendor/``, ``Pods/``) is not parsed by default. The flag outranks the
    ``trace_deps`` configuration key for this one command; read commands find
    a traced survey through that key, not through a one-off flag, exactly as
    with an opt-in backend.
    """
    parser.add_argument(
        "--trace-deps",
        type=_trace_deps_arg,
        default=None,
        dest="trace_deps",
        metavar="PKG,...|all",
        help="Also analyse installed dependency source (Mix deps/, "
             "node_modules/, virtualenv site-packages, package-manager "
             "vendor/, Pods/), which is skipped by default: a comma-"
             "separated list of package names, 'all', or 'none' to "
             "override the trace_deps config key. Traced files are "
             "classified tier 3.",
    )


def _unit_interval_arg(label: str):
    """argparse ``type=`` factory: require a float in the inclusive range [0.0, 1.0].

    Rejects e.g. ``compact --coverage 1.5`` / negative (WI-vusaf).
    0.0 and 1.0 are valid (module tests use both).
    """
    def _parse(raw: str) -> float:
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(
                f"{label} must be a number in [0.0, 1.0], got {raw!r}"
            ) from exc
        if not (0.0 <= value <= 1.0):
            raise argparse.ArgumentTypeError(
                f"{label} must be in the range [0.0, 1.0], got {value}"
            )
        return value
    return _parse


def _add_minimal_argument(parser: argparse.ArgumentParser) -> None:
    """Opt-in ``--minimal`` for subcommands that can auto-run an analysis (WI-bikod).

    Ten subcommands run a full analysis on a cache miss, via
    ``_get_or_run_analysis``. By default that path inherits every one of
    ``survey``'s side-emission defaults, so a caller who typed ``slice --files``
    also pays for three budget-tier preview files, up to 25 per-route handler
    slices, and the sketch pre-computation block — while ``slice --files``
    reads only ``nodes`` and ``edges``.

    ``--minimal`` is the one word that declines the set. It is deliberately
    OPT-IN: the standing ruling (WI-pijal) is that those artifacts earn their
    place, so the default path is unchanged and the skip happens only when asked
    for. It is not offered on ``survey`` itself, which already has
    ``--budgets`` / ``--no-sketch-fan-out`` / ``--no-handler-slices`` and whose
    user typed the verb that produces them.

    Two honest limits, both stated in the help text: on a warm tree the flag
    changes nothing (there is no analysis to shape), and a survey cached from a
    ``--minimal`` run carries no ``sketch_precomputed`` block, so a later
    ``sketch`` recomputes it live instead of reading it (every consumer site
    guards on its presence, so this degrades in time, never in correctness).
    """
    parser.add_argument(
        "--minimal",
        action="store_true",
        default=False,
        help="When this command has to run an analysis itself (no cached "
             "survey), skip the side outputs it does not read: budget-tier "
             "previews, per-handler slices, and sketch pre-computation. No "
             "effect when a cached survey is reused. A survey cached from a "
             "--minimal run makes a later `sketch` recompute its inputs.",
    )


def _add_path_argument(parser: argparse.ArgumentParser) -> None:
    """Standard repo-path argument shared by all subcommands (WI-munuv).

    Each subcommand accepts both forms interchangeably:

        hypergumbo <cmd> /path/to/repo       # positional
        hypergumbo <cmd> --path /path/...    # flag

    Both default to ``None`` here; the post-process in ``main()``
    resolves to ``"."`` when neither is set, and reports an error
    when both are set explicitly. Keeping the destination split
    (``path`` for positional, ``_path_flag`` for the option) is the
    only way to register both — argparse rejects two adds with the
    same dest. The post-process reunifies them so cmd functions can
    keep reading ``args.path`` unchanged.
    """
    parser.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Path to repo root (default: current directory)",
    )
    parser.add_argument(
        "--path",
        dest="_path_flag",
        metavar="PATH",
        default=None,
        help="Path to repo root (alternative to positional argument)",
    )


#: The one statement of what ``--input`` does on every command that reads a
#: survey: all but ``jank`` (which only discovers) resolve it through the same
#: discover-or-analyse step, so each says the same thing.
INPUT_HELP = (
    "Read this survey file. Default: the repository's cached survey, or a "
    "fresh analysis when there is none."
)

#: ``--input`` on the commands that only discover a survey and never run an
#: analysis (``jank``, ``split-suggest``): they must not promise a fresh one.
INPUT_HELP_DISCOVER_ONLY = (
    "Read this survey file. Default: the survey 'hypergumbo survey' cached "
    "for the repository. This command never runs an analysis itself."
)

#: The sketch budget when ``-t`` is not given; the help quotes it.
DEFAULT_SKETCH_TOKENS = 8000


def _backend_trust_name(value: str) -> str:
    """A backend named as ``--backend`` spells it (``rust-analyzer``) or as
    the trust store keys it (``rust_analyzer``): one backend either way."""
    return value.replace("-", "_")


def _add_input_argument(parser: argparse.ArgumentParser, help_text: str = INPUT_HELP) -> None:
    """Add ``--input`` with a shared help line: :data:`INPUT_HELP`, or
    :data:`INPUT_HELP_DISCOVER_ONLY` for a command that never analyses."""
    parser.add_argument(
        "--input", type=str, default=None, metavar="FILE", help=help_text)


def build_parser() -> argparse.ArgumentParser:
    # Main parser with comprehensive help
    main_description = """\
Generate codebase summaries for AI assistants and coding agents.

Quick start:
  hypergumbo .              Generate Markdown sketch (~8000 tokens default)
  hypergumbo . -t 16000     Larger sketch with more detail
  hypergumbo survey .       Full JSON analysis for tooling

Workflow:
  Most users only need 'sketch' (the default). For deeper analysis:
  1. hypergumbo survey .    → creates survey.json
  2. hypergumbo search X    → find symbols matching "X"
  3. hypergumbo explain X   → show callers/callees of symbol "X"
  4. hypergumbo slice       → extract subgraph from entry point

Security review (what the code does with the outside world):
  hypergumbo io-boundaries .
      Every call that reaches the filesystem, the network, a subprocess,
      the environment or IPC, grouped by type
  hypergumbo verify-claims --show example-claims > claims.yaml
  hypergumbo verify-claims --claims claims.yaml .
      Where untrusted input or a secret reaches a sink you forbid, with the
      route of each flow (exit 1 = a claim is violated)
  hypergumbo explain NAME
      Who calls NAME and what it calls, with lines
  hypergumbo verify-claims --help
      The claim format, every label and zone, how to add your own sources
      and sinks, and how far a flow is followed in each language"""

    main_epilog = """\
Examples:
  hypergumbo ~/myproject                    # Sketch at the default budget (~8000 tokens)
  hypergumbo ~/myproject -t 8000            # Sketch sized for 8k context
  hypergumbo . -t 4000 -x                   # Exclude test files
  hypergumbo survey . --compact                # LLM-friendly JSON output
  hypergumbo slice --entry main --reverse   # Find what calls main()
  hypergumbo routes                         # List API endpoints

Token budget guidelines (for sketch):
  1000    Brief overview (structure only)
  4000    Good balance for most LLMs
  8000    Detailed with many symbols
  16000   Comprehensive (large codebases)

For more help on a command: hypergumbo <command> --help
For help on ALL commands:   hypergumbo --help --all"""

    # Typed as the base class: _SubParsersAction is invariant in its parser
    # type, and the subcommand helpers take ArgumentParser's.
    p: argparse.ArgumentParser = _HypergumboParser(
        prog="hypergumbo",
        description=main_description,
        epilog=main_epilog,
        formatter_class=GroupedSubcommandHelpFormatter,
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Print version and exit",
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging (verbose internal diagnostics)",
    )
    p.add_argument(
        "--backend",
        choices=list(BACKEND_CHOICES),
        default=None,
        help=(
            "Say which analysis backends this run uses; may be given more "
            "than once. Every backend is used when it is installed "
            "('hypergumbo install-backend NAME' installs one). 'scip-python' "
            "(Python, through pyright) and 'scip-typescript' (TypeScript and "
            "JavaScript, through the TypeScript compiler) run none of the "
            "repository's code; scip-python starts pip and python from your "
            "PATH, in the repository's directory, to list the installed "
            "packages. 'rust-analyzer' (Rust) RUNS THE CRATE'S build.rs AND "
            "PROC MACROS, and 'scip-java' (Java and Kotlin) RUNS THE "
            "REPOSITORY'S MAVEN OR GRADLE BUILD: hypergumbo asks before "
            "either, and naming one here is a yes in advance, for a run with "
            "no terminal to ask. 'tree-sitter' turns all four off for this "
            "run. Without the flag: the environment (HYPERGUMBO_RUST_ANALYZER "
            "/ HYPERGUMBO_SCIP_PYTHON / HYPERGUMBO_SCIP_TYPESCRIPT / "
            "HYPERGUMBO_SCIP_JAVA; =0 turns one off), then the per-repository "
            "trust decision or the config tiers."
        ),
    )

    sub = p.add_subparsers(dest="command")

    # hypergumbo [path] [-t tokens] (default sketch mode)
    sketch_epilog = """\
Examples:
  hypergumbo sketch .                   # Auto-runs analysis if needed (~8000 tokens)
  hypergumbo sketch ~/project -t 16000  # Larger sketch with more detail
  hypergumbo sketch . -t 4000 -x        # Brief overview, no tests
  hypergumbo . -t 8000                  # Shorthand (sketch is default)

Caching:
  Results are cached in ~/.cache/hypergumbo/<repo>/<state>/
  First run analyzes the repo; subsequent runs are instant.
  Cache auto-invalidates when source files change.

Token budget guidelines:
  1000    Structure only (files, folders)
  4000    Good balance for most LLMs
  8000    Includes more symbols and docs
  16000   Comprehensive (large context windows)

Output is Markdown, printed to stdout. Pipe to a file or clipboard:
  hypergumbo . -t 4000 > summary.md
  hypergumbo . -t 4000 | pbcopy         # macOS clipboard
  hypergumbo . -t 4000 | xclip -sel c   # Linux clipboard"""

    p_sketch = sub.add_parser(
        "sketch",
        help="Generate token-budgeted Markdown sketch (default mode)",
        epilog=sketch_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_sketch)
    _add_input_argument(p_sketch)
    p_sketch.add_argument(
        "-t", "--tokens",
        type=_positive_token_budget,
        default=None,
        help=("Limit output to approximately N tokens (a positive integer; "
              f"default: {DEFAULT_SKETCH_TOKENS})"),
    )
    p_sketch.add_argument(
        "-x", "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="Exclude test files from analysis (faster for large codebases)",
    )
    p_sketch.add_argument(
        "--no-first-party-priority",
        action="store_false",
        dest="first_party_priority",
        help="Disable supply chain tier weighting in symbol ranking",
    )
    p_sketch.add_argument(
        "-e", "--exclude",
        action="append",
        default=[],
        dest="extra_excludes",
        metavar="PATTERN",
        help="Additional exclude pattern (can be repeated, e.g. -e '*.json' -e 'vendor')",
    )
    _add_trace_deps_argument(p_sketch)
    p_sketch.add_argument(
        "--config-extraction",
        choices=["heuristic", "embedding", "hybrid"],
        default="hybrid",
        dest="config_extraction_mode",
        help="Config file extraction mode: heuristic (fast), "
             "embedding (semantic, requires sentence-transformers), "
             "hybrid (heuristics first, then embeddings; default)",
    )
    p_sketch.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Print progress messages to stderr",
    )
    p_sketch.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Show progress on stderr: the phase, elapsed time, and a stack heartbeat "
             "every 30s (HG_HEARTBEAT=N sets the interval, 0 disables) "
             "(default: on, use --no-progress to disable)",
    )
    p_sketch.add_argument(
        "--readme-debug",
        action="store_true",
        dest="readme_debug",
        help="Show README extraction debug info (k-scores, timing) to stderr",
    )
    p_sketch.add_argument(
        "--max-config-files",
        type=int,
        default=15,
        help="Maximum config files to process in embedding mode (default: 15)",
    )
    p_sketch.add_argument(
        "--fleximax-lines",
        type=int,
        default=100,
        help="Base sample size for log-scaled line sampling (default: 100)",
    )
    p_sketch.add_argument(
        "--max-chunk-chars",
        type=int,
        default=800,
        help="Maximum characters per chunk for embedding (default: 800)",
    )
    p_sketch.add_argument(
        "--no-language-proportional",
        action="store_false",
        dest="language_proportional",
        help="Disable language-proportional symbol selection (enabled by default)",
    )
    p_sketch.add_argument(
        "--with-source",
        action="store_true",
        dest="with_source",
        default=True,
        help="Include source file contents (default: enabled)",
    )
    p_sketch.add_argument(
        "--no-source",
        action="store_false",
        dest="with_source",
        help="Omit source file contents from sketch output",
    )
    p_sketch.add_argument(
        "--no-secret-scan",
        action="store_true",
        dest="no_secret_scan",
        help="Skip secret scanning (not recommended)",
    )
    p_sketch.add_argument(
        "--no-comparison-sketches",
        action="store_true",
        dest="no_comparison_sketches",
        help="Skip the 4x/16x comparison sketches and the representativeness "
             "table (faster; useful for batch/scripted single-budget runs)",
    )
    p_sketch.add_argument(
        "--locale",
        type=str,
        default=None,
        metavar="CODE",
        help="Analyze translated docs for this locale instead of English "
             "(e.g., --locale ja-jp). By default, translated documentation "
             "directories are excluded to avoid processing duplicate content.",
    )
    p_sketch.add_argument(
        "--require-section",
        action="append",
        default=[],
        dest="require_sections",
        metavar="NAME",
        help="Require a section even under budget pressure "
             "(repeatable; e.g., --require-section 'Key Symbols'). "
             "Valid: Entry Points, Data Models, Source Files, Key Symbols, "
             "Additional Files, Source Files Content, Additional Files Content",
    )
    p_sketch.set_defaults(func=cmd_sketch, first_party_priority=True, language_proportional=True)

    # hypergumbo survey (aka the deprecated `run` alias)
    run_epilog = """\
Examples:
  hypergumbo survey .                      # Full analysis → cached in ~/.cache/hypergumbo/
  hypergumbo survey . --out analysis.json  # Custom output file (plus side-outputs, see below)
  hypergumbo survey . --out analysis.json --budgets none --no-handler-slices
                                        # Single output file (no side-outputs)
  hypergumbo survey . --compact            # LLM-friendly: top symbols + summary
  hypergumbo survey . --first-party-only   # Exclude vendored/external code

Side-outputs alongside --out:
  In addition to the path you pass, `survey` writes:
    <stem>.4k.json / .16k.json / .64k.json   compact-tier previews at the same
                                              prefix as --out (see --budgets
                                              or --no-sketch-fan-out)
    <stem>.slices/                            a subdirectory of per-route
                                              handler slices and an index
                                              (see --no-handler-slices,
                                              --max-handler-slices)
  Suppress everything with: --no-sketch-fan-out --no-handler-slices
  (Equivalent: --budgets none --no-handler-slices.)
  Compress all JSON outputs with: --gzip --out foo.json.gz (raw JSON is
  ~95% gzip-reducible on large repos).

After running, use search/explain/slice to query the results:
  hypergumbo sketch .                   # Auto-discovers cached results
  hypergumbo search "parse"             # Find symbols containing "parse"
  hypergumbo explain "main"             # Show callers/callees of main
  hypergumbo slice --entry main         # Extract subgraph from main()

Cache location:
  ~/.cache/hypergumbo/<repo-fingerprint>/results/<state-hash>/<analyzer-identity>/
  Results are cached per repo state AND per analyzer identity (so
  dev edits and stable releases don't poison each other's cache).
  Auto-invalidated when files change."""

    # ADR-0042 (WI-vatuf): ``survey`` is the primary verb; ``run`` is a
    # deprecated one-minor-version alias (fully functional, warns on use). Under
    # ``aliases=``, argparse records the actually-typed verb in ``args.command``,
    # so cmd_run gates the deprecation warning on ``command == "run"``.
    p_run = sub.add_parser(
        "survey",
        aliases=["run"],
        help="Survey the repository; save the full analysis to survey.json",
        epilog=run_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_run)
    p_run.add_argument(
        "--out",
        default=None,
        help="Output JSON path (default: ~/.cache/hypergumbo/<repo>/<state>/). "
             "Side-outputs are written alongside: compact-tier previews "
             "(<stem>.{4k,16k,64k}.json — see --budgets or "
             "--no-sketch-fan-out) at the same prefix, and a "
             "<stem>.slices/ subdirectory of per-route handler slices "
             "(see --no-handler-slices, --max-handler-slices). Pass "
             "`--no-sketch-fan-out --no-handler-slices` to get exactly "
             "one output file. Pair with `--gzip` to write gzipped "
             "JSON. See the epilog for the full layout.",
    )
    p_run.add_argument(
        "--max-tier",
        type=int,
        choices=[1, 2, 3, 4],
        default=None,
        dest="max_tier",
        help="Filter output by supply chain tier (1=first-party, 2=+internal, "
             "3=+external, 4=+derived). Default: 3 (excludes derived/minified).",
    )
    p_run.add_argument(
        "--first-party-only",
        action="store_const",
        const=1,
        dest="max_tier",
        help="Only include first-party code (shortcut for --max-tier 1)",
    )
    p_run.add_argument(
        "--include-docs",
        action="store_true",
        default=False,
        dest="include_docs",
        help="Include documentation/config/CSS/metadata nodes (markdown sections, "
             "TOML tables, CSS selectors, .gitignore patterns, npm scripts, pip "
             "requirements) in output. By default these are excluded to reduce noise.",
    )
    p_run.add_argument(
        "--max-files",
        type=int,
        default=None,
        dest="max_files",
        help="Maximum files each language analyzer reads: the first N it "
             "finds, in discovery order (for large repos). Linkers are not "
             "bounded; neither are the SCIP backends, which index the "
             "whole repository.",
    )
    p_run.add_argument(
        "--max-file-bytes",
        type=int,
        default=None,
        dest="max_file_bytes",
        help="Skip files exceeding this size in bytes (default: no limit)",
    )
    p_run.add_argument(
        "--compact",
        action="store_true",
        help="Compact output: include top symbols by centrality coverage with "
             "bag-of-words summary of omitted items (LLM-friendly)",
    )
    p_run.add_argument(
        "--coverage",
        type=_unit_interval_arg("--coverage"),
        default=0.8,
        help="Target centrality coverage for --compact mode (0.0-1.0, default: 0.8)",
    )
    p_run.add_argument(
        "--connectivity",
        action="store_true",
        dest="connectivity",
        default=True,
        help="'connected core' for --compact mode: connectivity-aware selection "
             "that bridges disconnected entrypoints. This is the DEFAULT; the "
             "flag is retained as an explicit no-op because it shipped in "
             "v7.0.0. Pass --no-connectivity for centrality-ranked selection.",
    )
    p_run.add_argument(
        "--no-connectivity",
        action="store_false",
        dest="connectivity",
        help="centrality-ranked (most-important-first) --compact selection, "
             "matching the sketch. Trades a connected crop for an importance "
             "ordering; see the compact section of the spec.",
    )
    p_run.add_argument(
        "--budgets",
        type=str,
        default=None,
        dest="budgets",
        help="Generate output files at token budgets. Comma-separated specs "
             "like '4k,16k,64k'. Use 'default' for standard budgets (4k,16k,64k), "
             "'none' to disable. Default: generate budget files alongside full output.",
    )
    p_run.add_argument(
        "--tiers",
        type=str,
        default=None,
        dest="budgets",  # Maps to same dest as --budgets
        help=argparse.SUPPRESS,  # Hidden (deprecated alias for --budgets)
    )
    p_run.add_argument(
        "-e", "--exclude",
        action="append",
        default=[],
        dest="extra_excludes",
        metavar="PATTERN",
        help="Additional exclude pattern (can be repeated, e.g. -e '*.json' -e 'vendor')",
    )
    _add_trace_deps_argument(p_run)
    p_run.add_argument(
        "--frameworks",
        type=str,
        default=None,
        metavar="SPEC",
        help="Framework detection mode: 'none' (skip), 'all' (exhaustive), "
             "or comma-separated list (e.g., 'fastapi,celery'). "
             "Default: auto-detect based on detected languages.",
    )
    p_run.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Show progress on stderr: the phase, elapsed time, and a stack heartbeat "
             "every 30s (HG_HEARTBEAT=N sets the interval, 0 disables) "
             "(default: on, use --no-progress to disable)",
    )
    p_run.add_argument(
        "--locale",
        type=str,
        default=None,
        metavar="CODE",
        help="Analyze translated docs for this locale instead of English "
             "(e.g., --locale ja-jp). By default, translated documentation "
             "directories are excluded to avoid processing duplicate content.",
    )
    p_run.add_argument(
        "--no-handler-slices",
        action="store_true",
        dest="no_handler_slices",
        help="Disable per-route-handler forward slices. By default "
             "`run` emits slice.handler.<METHOD>.<path>.json for each "
             "detected handler into a ``<out-stem>.slices/`` subdirectory next "
             "to --out (capped at --max-handler-slices). Use this flag to "
             "skip the extra files entirely.",
    )
    p_run.add_argument(
        "--max-handler-slices",
        type=int,
        default=_DEFAULT_MAX_HANDLER_SLICES,
        metavar="N",
        help=f"Maximum per-handler forward slices to emit (default: "
             f"{_DEFAULT_MAX_HANDLER_SLICES}). Overflow handlers are listed in "
             f"the ``<out-stem>.slices/slice.handler.index.json`` companion "
             f"file with pointers to re-derive on demand.",
    )
    # Large repos produce JSON outputs of hundreds of MB that gzip to a small
    # fraction of their uncompressed size (WI-kojob). `--gzip` writes the main output and any
    # budget-tier outputs as `.gz`; pair with `--out foo.json.gz`.
    p_run.add_argument(
        "--gzip",
        action="store_true",
        dest="gzip_output",
        default=False,
        help="Write the main output and any budget-tier outputs as "
             "gzipped JSON. Pair with `--out foo.json.gz`. Downstream "
             "tools like `zcat foo.json.gz | jq .` round-trip cleanly.",
    )
    # `--no-sketch-fan-out` is an explicit named alias (WI-kojob) for
    # `--budgets none` — surfaced in argparse so it shows up in --help
    # alongside `--no-handler-slices` (the symmetric side-output
    # suppressor).
    p_run.add_argument(
        "--no-sketch-fan-out",
        action="store_true",
        dest="no_sketch_fan_out",
        default=False,
        help="Skip emission of the precomputed sketch-tier preview "
             "files (`<stem>.{4k,16k,64k}.json`). Equivalent to "
             "`--budgets none`; wins over an explicit `--budgets ...` "
             "value.",
    )
    p_run.add_argument(
        "--reproducible",
        action="store_true",
        default=False,
        help="Byte-reproducible output: two runs on the same tree with the "
             "same hypergumbo write identical JSON. Run ids become "
             "content-derived (sha256:) and timestamps and durations fixed "
             "values (SOURCE_DATE_EPOCH if set, else 1970-01-01T00:00:00Z); "
             "marked by reproducibility_context.byte_reproducible.",
    )
    p_run.set_defaults(func=cmd_run)

    # hypergumbo slice
    slice_epilog = """\
Examples:
  hypergumbo slice --entry main              # Forward slice from main()
  hypergumbo slice --entry main --reverse    # What calls main()?
  hypergumbo slice --entry "UserService"     # Slice from a class
  hypergumbo slice --list-entries            # Show detected entry points
  hypergumbo slice --entry auto              # Auto-detect entry point
  hypergumbo slice --entry main --flat       # Output for external tools
  hypergumbo slice --files changed.txt       # Find files affected by changes

Output format:
  Default: {schema_version, view, feature: {nodes, edges, ...}}
  --inline: Same as default, but feature includes full node/edge objects
  --flat:   {nodes: [...], edges: [...]} - simple format for external tools
  --files:  List of dependent file paths (for smart test selection)

Use cases:
  - Understand what code main() depends on (forward slice)
  - Find all callers of a function (reverse slice)
  - Extract a focused subgraph for debugging or review
  - Smart test selection: find tests affected by changed files

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_slice = sub.add_parser(
        "slice",
        help="Extract subgraph from an entry point",
        epilog=slice_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_slice)
    _add_trace_deps_argument(p_slice)
    p_slice.add_argument(
        "--entry",
        default="auto",
        help="Entrypoint to slice from: symbol name, file path, node ID, "
             "'module:name' shorthand (e.g. cli:main), or 'auto' to detect "
             "automatically (default: auto)",
    )
    p_slice.add_argument(
        "--list-entries",
        action="store_true",
        help="List detected entrypoints and exit (do not slice)",
    )
    p_slice.add_argument(
        "--out",
        default=None,
        help="Output JSON path (default: slice.<entry-name>.json)",
    )
    _add_input_argument(p_slice)
    p_slice.add_argument(
        "--max-hops",
        type=int,
        default=None,
        help="Maximum traversal depth (default: unlimited, bounded by --max-files)",
    )
    p_slice.add_argument(
        "--max-files",
        type=int,
        default=100,
        help="Maximum number of files to include (default: 100)",
    )
    p_slice.add_argument(
        "--min-confidence",
        type=float,
        default=0.0,
        help="Minimum edge confidence to follow (default: 0.0)",
    )
    p_slice.add_argument(
        "--exclude-tests",
        action="store_true",
        help="Exclude test files from the slice",
    )
    p_slice.add_argument(
        "--exclude-utility",
        action="store_true",
        help="Exclude utility files (docs, examples, scripts) from the slice",
    )
    p_slice.add_argument(
        "--reverse",
        action="store_true",
        help="Reverse slice: find callers of the entry point (what calls X?)",
    )
    p_slice.add_argument(
        "--max-tier",
        type=int,
        choices=[1, 2, 3, 4],
        default=None,
        dest="max_tier",
        help="Stop at supply chain tier boundary (1=first-party only, "
             "2=+internal, 3=+external, 4=all). Default: no tier filtering.",
    )
    p_slice.add_argument(
        "--hub-threshold",
        type=_nonneg_int_arg("--hub-threshold"),
        default=50,
        dest="hub_threshold",
        help="Prune hub nodes: nodes with more outgoing (forward) or incoming "
             "(reverse) edges than this threshold are included but not traversed. "
             "Prevents slice explosion through high-degree utility functions "
             "(default: 50). Use --hub-threshold 0 to disable.",
    )
    p_slice.add_argument(
        "--exclude-imports",
        action="store_true",
        dest="exclude_imports",
        help="Exclude import/module edges from both traversal and output. "
             "Produces a call-graph-only slice, removing file-level package "
             "dependencies that can constitute 60%%+ of edges in large codebases.",
    )
    p_slice.add_argument(
        "--language",
        default=None,
        help="Filter entry point matches to this language (e.g., python, javascript)",
    )
    p_slice.add_argument(
        "--inline",
        action="store_true",
        help="Include full node/edge objects in output (not just IDs). "
             "Makes slice.json self-contained without needing the survey.",
    )
    p_slice.add_argument(
        "--flat",
        action="store_true",
        help="Output flat structure with just nodes/edges arrays at top level. "
             "Useful for external tools expecting {nodes: [...], edges: [...]}. "
             "Implies --inline.",
    )
    p_slice.add_argument(
        "--group-by-module",
        action="store_true",
        dest="group_by_module",
        help="Group output nodes by file/module path. Implies --inline. "
             "Adds 'modules' dict (path → nodes) and 'module_edges' summary.",
    )
    p_slice.add_argument(
        "--dataflow",
        action="store_true",
        help="Only follow edges where a write/mutate at the source connects to "
             "a read at the destination. Produces tighter slices of "
             "actual data dependencies. Edges without access_mode metadata are "
             "still followed.",
    )
    p_slice.add_argument(
        "--io-boundary",
        default=None,
        metavar="CATEGORY",
        dest="io_boundary",
        help="Filter the slice to edges that reach the named I/O boundary "
             "category (e.g. fs_read, fs_write, net_send, subprocess). The "
             "classification is computed ephemerally from the io_primitives "
             "catalogs at slice time — there is no persisted io_boundary field "
             "(see `hypergumbo io-boundaries`, the canonical full-graph view). "
             "It reads the catalogues io-boundaries reads, under the three "
             "flags below.",
    )
    _add_io_catalogue_flags(p_slice)
    p_slice.add_argument(
        "--files",
        default=None,
        metavar="FILE",
        help="File containing list of changed paths (one per line). "
             "Finds all symbols in these files and performs reverse slice to "
             "identify dependent files. Used for smart test selection.",
    )
    p_slice.add_argument(
        "--output",
        default=None,
        metavar="FILE",
        help="Output file for --files mode (list of dependent file paths). "
             "If not specified, writes to stdout.",
    )
    _add_minimal_argument(p_slice)
    p_slice.set_defaults(func=cmd_slice)

    # hypergumbo search
    search_epilog = """\
Examples:
  hypergumbo search "parse"               # Find symbols containing "parse"
  hypergumbo search "User" --kind class   # Find classes with "User"
  hypergumbo search "test" --limit 50     # Show more results
  hypergumbo search "handle" --language python

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_search = sub.add_parser(
        "search",
        help="Find symbols by name pattern",
        epilog=search_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_search.add_argument(
        "pattern",
        help="Pattern to search for (case-insensitive substring match)",
    )
    _add_path_argument(p_search)
    _add_input_argument(p_search)
    p_search.add_argument(
        "--kind",
        default=None,
        help="Filter by symbol kind (e.g., function, class, method)",
    )
    p_search.add_argument(
        "--language",
        default=None,
        help="Filter by language (e.g., python, javascript)",
    )
    p_search.add_argument(
        "--limit",
        type=_positive_result_limit,
        default=20,
        help="Maximum number of results to show; must be a positive integer "
             "(default: 20). The header always reports the total match count.",
    )
    _add_minimal_argument(p_search)
    p_search.set_defaults(func=cmd_search)

    # hypergumbo routes
    routes_epilog = """\
Examples:
  hypergumbo routes                       # Show all detected endpoints
  hypergumbo routes --language python     # Filter by language

Detects: Flask routes, FastAPI endpoints, Express routes, Django URLs, etc.

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_routes = sub.add_parser(
        "routes",
        help="List detected API routes and endpoints",
        epilog=routes_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_routes)
    _add_input_argument(p_routes)
    p_routes.add_argument(
        "--language",
        default=None,
        help="Filter by language (e.g., python, javascript)",
    )
    # routes excludes test-file routes by default (WI-godos). Use
    # --include-tests to opt back in. The `-x` / `--exclude-tests` flag
    # is kept as a no-op alias so existing scripts don't break.
    p_routes.add_argument(
        "--include-tests",
        action="store_true",
        dest="include_tests",
        help="Include routes from test files (default: excluded)",
    )
    p_routes.add_argument(
        "-x",
        "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="(deprecated; excluded by default) Exclude routes from test files",
    )
    p_routes.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text). JSON goes to stdout; the run "
             "summary goes to stderr so stdout stays machine-parseable.",
    )
    _add_minimal_argument(p_routes)
    p_routes.set_defaults(func=cmd_routes)

    # hypergumbo explain
    explain_epilog = """\
Examples:
  hypergumbo explain "main"               # Show what main calls and is called by
  hypergumbo explain "UserService"        # Explain a class
  hypergumbo explain "parse_config"       # Explain a specific function
  hypergumbo explain "foo" --provenance   # Include derivation chains per edge
  hypergumbo explain "main" --first       # Pick the first match if ambiguous
  hypergumbo explain "main" --language go # Disambiguate by language
  hypergumbo explain "main" --file cmd/server.go  # Disambiguate by file suffix

Shows: Symbol location, origin passes, callers (what calls it), callees (what it calls).
Edge types are shown inline. Use --provenance to see which symbols each linker
consumed to construct each edge (PROV wasDerivedFrom).

A name matching symbols in more than one file is AMBIGUOUS: explain errors and
lists the candidates (matching `slice`). Use --language / --file to narrow, or
--first to accept the top match.

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_explain = sub.add_parser(
        "explain",
        help="Show callers and callees of a symbol",
        epilog=explain_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_explain.add_argument(
        "symbol",
        help="Symbol name to explain (case-insensitive)",
    )
    _add_path_argument(p_explain)
    _add_input_argument(p_explain)
    p_explain.add_argument(
        "-x",
        "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="Exclude callers/callees from test files",
    )
    p_explain.add_argument(
        "--with-source",
        action="store_true",
        dest="with_source",
        default=True,
        help="Show source code for symbol, callers, and callees (default: enabled)",
    )
    p_explain.add_argument(
        "--no-source",
        action="store_false",
        dest="with_source",
        help="Omit source code from explain output",
    )
    p_explain.add_argument(
        "-t",
        "--tokens",
        type=_positive_token_budget,
        default=None,
        dest="tokens",
        help="Token budget for source code (must be a positive integer; omits low-priority sources when exceeded)",
    )
    p_explain.add_argument(
        "--provenance",
        action="store_true",
        default=False,
        dest="provenance",
        help="Show derivation chains (derived_from) for each edge",
    )
    # Disambiguation / bounding flags (parity with `symbols`; WI-nanut).
    p_explain.add_argument(
        "--language",
        default=None,
        help="Filter matches to this language (e.g., python, go)",
    )
    p_explain.add_argument(
        "--file",
        default=None,
        help="Filter matches to files whose path ends with this suffix",
    )
    p_explain.add_argument(
        "--first",
        action="store_true",
        default=False,
        help="Show only the first match instead of erroring on ambiguity",
    )
    p_explain.add_argument(
        "--limit",
        type=_positive_int_arg("--limit"),
        default=None,
        help="Maximum number of symbol sections to show (default: all)",
    )
    _add_minimal_argument(p_explain)
    p_explain.set_defaults(func=cmd_explain)

    # hypergumbo catalog
    catalog_epilog = """\
Examples:
  hypergumbo catalog                      # List all analyzers

Shows which languages and frameworks hypergumbo can analyze.
The output begins with passes suggested for your current directory."""

    p_catalog = sub.add_parser(
        "catalog",
        aliases=["catalogue"],
        help="List analysis passes (analyzers, linkers) and framework patterns",
        epilog=catalog_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_catalog.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_catalog.set_defaults(func=cmd_catalog)

    # hypergumbo build-grammars
    p_build = sub.add_parser(
        "build-grammars",
        help="Build tree-sitter grammars from source (Lean, Wolfram, Circom)",
    )
    p_build.add_argument(
        "--check",
        action="store_true",
        help="Check grammar availability without building",
    )
    p_build.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_build.set_defaults(func=cmd_build_grammars)

    # hypergumbo install-gitleaks
    p_gitleaks = sub.add_parser(
        "install-gitleaks",
        help="Install gitleaks for secret scanning",
    )
    p_gitleaks.add_argument(
        "--check",
        action="store_true",
        help="Check if gitleaks is installed without installing",
    )
    p_gitleaks.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_gitleaks.set_defaults(func=cmd_install_gitleaks)

    # hypergumbo uninstall-gitleaks
    p_uninstall_gitleaks = sub.add_parser(
        "uninstall-gitleaks",
        help="Uninstall gitleaks secret scanner",
    )
    p_uninstall_gitleaks.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_uninstall_gitleaks.set_defaults(func=cmd_uninstall_gitleaks)

    # hypergumbo install-backend
    p_install_backend = sub.add_parser(
        "install-backend",
        help=(
            "Install type-checker backends (scip-python, scip-typescript, "
            "scip-java, rust-analyzer) and what they need, in hypergumbo's own folder"
        ),
    )
    p_install_backend.add_argument(
        "backends", nargs="+", choices=list(_BACKEND_LANGUAGES), metavar="NAME",
        help=f"One or more of {', '.join(_BACKEND_LANGUAGES)}",
    )
    p_install_backend.add_argument(
        "--check", action="store_true",
        help="Say whether each is installed, without installing; exit 1 iff one is not",
    )
    p_install_backend.add_argument("--quiet", action="store_true", help="Print the outcome only")
    p_install_backend.set_defaults(func=cmd_install_backend)

    # hypergumbo install-rust-analyzer
    p_install_ra = sub.add_parser(
        "install-rust-analyzer",
        help=(
            "Install rust-analyzer (via rustup, into your default toolchain) "
            "for the SCIP-backed Rust analyzer"
        ),
    )
    p_install_ra.add_argument(
        "--check",
        action="store_true",
        help="Check if rust-analyzer is installed without installing",
    )
    p_install_ra.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_install_ra.set_defaults(func=cmd_install_rust_analyzer)

    # hypergumbo trust-backend (ADR-0045)
    p_trust = sub.add_parser(
        "trust-backend",
        help=(
            "Record a per-repository decision to allow (or refuse) a backend "
            "that executes the analysed repository's code"
        ),
    )
    p_trust.add_argument(
        "backend_name",
        metavar="BACKEND",
        type=_backend_trust_name,
        help=("Backend to decide about (rust-analyzer or scip-java; the "
              "rust_analyzer and scip_java spellings are accepted too)"),
    )
    p_trust.add_argument(
        "path", nargs="?", default=".", help="Repository root (default: .)",
    )
    p_trust.add_argument(
        "--revoke", action="store_true", help="Record a refusal instead of a grant",
    )
    p_trust.add_argument(
        "--show", action="store_true", help="Print the recorded decision and exit",
    )
    p_trust.set_defaults(func=cmd_trust_backend)

    # hypergumbo trust-catalogues (ADR-0061 ruling 4)
    p_trust_cat = sub.add_parser(
        "trust-catalogues",
        aliases=["trust-catalogs"],
        help=(
            "Record a per-repository decision to load (or refuse) the "
            "catalogue data a repository's own .hypergumbo.toml names"
        ),
    )
    p_trust_cat.add_argument(
        "path", nargs="?", default=".", help="Repository root (default: .)",
    )
    p_trust_cat.add_argument(
        "--revoke", action="store_true", help="Record a refusal instead of a grant",
    )
    p_trust_cat.add_argument(
        "--show", action="store_true", help="Print the recorded decision and exit",
    )
    p_trust_cat.set_defaults(func=cmd_trust_catalogues)

    # hypergumbo backend-agreement (ADR-0057 §5)
    p_agree = sub.add_parser(
        "backend-agreement",
        help=(
            "Measure how two backends agree on one language, from a survey "
            "artifact's provenance slot (the only evidence that may change "
            "which backend wins by default)"
        ),
    )
    p_agree.add_argument("artifact", metavar="ARTIFACT", help="A survey artifact (JSON)")
    p_agree.add_argument(
        "--format", choices=["md", "json"], default="md",
        help="Output format: md (the committed docs/audits/ form, default) or json",
    )
    p_agree.add_argument("--out", metavar="FILE", help="Write to FILE instead of stdout")
    p_agree.set_defaults(func=cmd_backend_agreement)

    # hypergumbo uninstall-rust-analyzer
    p_uninstall_ra = sub.add_parser(
        "uninstall-rust-analyzer",
        help=(
            "Uninstall rust-analyzer (removes the rustup component from your "
            "default toolchain if present)"
        ),
    )
    p_uninstall_ra.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_uninstall_ra.set_defaults(func=cmd_uninstall_rust_analyzer)

    # hypergumbo cache-status
    cache_status_epilog = """\
Examples:
  hypergumbo cache-status              # Aggregate report + honk if over threshold
  hypergumbo cache-status --per-repo   # Per-repo breakdown (find the bloat source)

The honk-threshold warning fires when total cache size exceeds 1.0 GB.
Configure via HYPERGUMBO_CACHE_HONK_GB=<N> (set to 0 to silence)."""
    p_cache_status = sub.add_parser(
        "cache-status",
        help="Show cache status and statistics",
        epilog=cache_status_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_cache_status.add_argument(
        "--per-repo",
        action="store_true",
        help="List size, entry count, and last-used time per repo subdirectory",
    )
    p_cache_status.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_cache_status.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_cache_status.set_defaults(func=cmd_cache_status)

    # hypergumbo cache-clear
    cache_clear_epilog = """\
Examples:
  hypergumbo cache-clear                              # Clear entire cache
  hypergumbo cache-clear --older-than 7               # Clear entries older than 7 days
  hypergumbo cache-clear --dry-run                    # Preview what would be deleted
  hypergumbo cache-clear --repo <id>                  # Clear one repo's entire subtree
  hypergumbo cache-clear --repo <id> --keep-latest 5  # Keep 5 newest state entries

The cache stores analysis results and embeddings for each repository.
Clearing it forces re-analysis on next run (slower but ensures fresh results)."""

    p_cache_clear = sub.add_parser(
        "cache-clear",
        help="Clear the hypergumbo cache",
        epilog=cache_clear_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_cache_clear.add_argument(
        "--older-than",
        type=int,
        metavar="DAYS",
        help="Only remove entries older than N days",
    )
    p_cache_clear.add_argument(
        "--repo",
        type=str,
        metavar="FINGERPRINT",
        help="Restrict deletion to one repo's subtree (top-level fingerprint dir name)",
    )
    p_cache_clear.add_argument(
        "--keep-latest",
        type=int,
        metavar="N",
        help=(
            "With --repo: keep the N most recent state-hash entries under "
            "<repo>/results/ and delete the rest"
        ),
    )
    p_cache_clear.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deleted without deleting",
    )
    p_cache_clear.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_cache_clear.set_defaults(func=cmd_cache_clear)

    # hypergumbo install-embeddings
    p_install_embeddings = sub.add_parser(
        "install-embeddings",
        help="Install embedding dependencies (sentence-transformers)",
    )
    p_install_embeddings.add_argument(
        "--check",
        action="store_true",
        help="Check if embeddings are installed without installing",
    )
    p_install_embeddings.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_install_embeddings.set_defaults(func=cmd_install_embeddings)

    # hypergumbo uninstall-embeddings
    p_uninstall_embeddings = sub.add_parser(
        "uninstall-embeddings",
        help="Uninstall embedding dependencies",
    )
    p_uninstall_embeddings.add_argument(
        "--all",
        action="store_true",
        help="Also remove PyTorch (~2GB)",
    )
    p_uninstall_embeddings.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_uninstall_embeddings.set_defaults(func=cmd_uninstall_embeddings)

    # hypergumbo add-extras (single umbrella over every extras component;
    # WI-josif).
    p_add_extras = sub.add_parser(
        "add-extras",
        help="Install all optional extras (grammars, gitleaks, embeddings, and every type-checker backend)",
    )
    p_add_extras.add_argument(
        "--check",
        action="store_true",
        help="Print availability table and exit; exit 1 iff any component is missing",
    )
    p_add_extras.add_argument(
        "--skip",
        default=None,
        metavar="COMPONENTS",
        help=(
            "Comma-separated list of components to skip "
            "(grammars,gitleaks,embeddings," + ",".join(_BACKEND_LANGUAGES) + ")"
        ),
    )
    p_add_extras.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_add_extras.set_defaults(func=cmd_add_extras)

    # hypergumbo remove-extras
    p_remove_extras = sub.add_parser(
        "remove-extras",
        help="Uninstall optional extras (grammars, gitleaks, embeddings, and the backends hypergumbo installed)",
    )
    p_remove_extras.add_argument(
        "--skip",
        default=None,
        metavar="COMPONENTS",
        help=(
            "Comma-separated list of components to skip "
            "(grammars,gitleaks,embeddings," + ",".join(_BACKEND_LANGUAGES) + ")"
        ),
    )
    p_remove_extras.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_remove_extras.set_defaults(func=cmd_remove_extras)

    # hypergumbo test-coverage
    # The "production functions" denominator (WI-rakol) is shared by
    # test-coverage and dead-code-maybe (both derive it from
    # ``production_callables``); document it once, in both epilogs.
    production_fn_doc = (
        '"Production functions" (the shared denominator for both '
        "test-coverage and\n"
        "dead-code-maybe) are the non-test function/method symbols, "
        "excluding\n"
        "the stand-in nodes linkers add for calls they cannot bind.  dead = production - reachable."
    )
    dead_code_epilog = production_fn_doc + (
        "\n\nAn unreached function is reported only where the run can see "
        "callers: at\n"
        "least one call edge must land on some function (or method) of its "
        "language.\n"
        "Where none does, the analyzer may emit no call edges for that "
        "language at\n"
        "all, and its unreached callables are counted and listed as withheld "
        "(text:\n"
        "'withheld, no call evidence'; JSON: no_call_evidence_groups and\n"
        "no_call_evidence_withheld), not as dead."
        "\n\nA call the run could not bind is not read as no call. A function "
        "that is\n"
        "reached only when each unresolved call is taken to run the functions "
        "its name,\n"
        "argument count and receiver type admit is listed as withheld (text: "
        "'withheld,\n"
        "reached only through an unresolved call'; JSON: "
        "unresolved_call_withheld), not as\n"
        "dead."
    )

    test_coverage_epilog = """\
Examples:
  hypergumbo test-coverage .                  # Show coverage summary
  hypergumbo test-coverage . --format json    # JSON output for tooling
  hypergumbo test-coverage . --top 10         # Top 10 hot/cold spots
  hypergumbo test-coverage . --max-tests 0    # Only show untested functions

Analyzes the call graph to estimate which functions are tested.
Does NOT execute code - uses static analysis only.
Language agnostic - works with any language hypergumbo supports.

Recall caveat: empirical false-negative rate ~20% across
4 languages measured in UAT 2026-04-13. The tool has high precision
but limited recall: tests that reach production code via reflection,
dispatch macros, or visitor patterns produce 'untested' false alarms.
Known per-language blind spots are listed in every text-format run as
a footer, and in JSON output under the 'caveats' field. Treat
'untested' as 'unreached by static call graph', not 'definitely
untested', before taking action on the cold-spot list.

Auto-discovers cached results from 'hypergumbo survey', or specify --input.

""" + production_fn_doc

    p_test_cov = sub.add_parser(
        "test-coverage",
        help="Estimate test coverage from call graph (static analysis)",
        epilog=test_coverage_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_test_cov)
    _add_input_argument(p_test_cov)
    p_test_cov.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_test_cov.add_argument(
        "--min-tests",
        type=int,
        default=None,
        help="Only show functions called by at least N tests",
    )
    p_test_cov.add_argument(
        "--max-tests",
        type=int,
        default=None,
        help="Only show functions called by at most N tests (0 = untested only)",
    )
    p_test_cov.add_argument(
        "--top",
        type=int,
        default=None,
        help="Limit output to top N hot/cold spots",
    )
    _add_minimal_argument(p_test_cov)
    p_test_cov.set_defaults(func=cmd_test_coverage)

    # hypergumbo jank (ADR-0065)
    p_jank = sub.add_parser(
        "jank",
        help="Churn over the commit history, joined to complexity, callers and tests",
        description=(
            "Where in the code, and when, did the work go into reworking existing\n"
            "code rather than writing new code? Reads the first-parent history once\n"
            "and splits every commit, file by file, into new code, churn (lines\n"
            "added and deleted in a file that already existed) and whole-file\n"
            "deletions; normalises churn per package by the package's size at the\n"
            "time. With a survey (--input, or one cached by 'hypergumbo survey'),\n"
            "each file also gets its complexity, readability band, callers and\n"
            "untested functions, as separate columns. Never runs a survey itself.\n"
            "No author names or emails are read."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_jank)
    _add_input_argument(p_jank, INPUT_HELP_DISCOVER_ONLY)
    p_jank.add_argument("--period", choices=["quarter", "month", "release"],
                        default="quarter", help="Columns of time (default: quarter)")
    p_jank.add_argument("--fiscal-start-month", type=int, default=1, metavar="N",
                        help="First month of the year for quarters, 1-12 (default: 1)")
    p_jank.add_argument("--tags", default="*", metavar="PATTERN",
                        help="Tags that end a release, for --period release (default: all)")
    p_jank.add_argument("--include-mechanical", action="store_true",
                        help="Count flagged mechanical commits (formatter-shaped, or in "
                             ".git-blame-ignore-revs) in the cells; they are listed either way")
    p_jank.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                        help="Leave paths matching PATTERN (fnmatch; * crosses /) out of "
                             "the cells, as for generated and vendored paths; repeatable. "
                             "Excluded lines are reported")
    p_jank.add_argument("--depth", type=int, default=2, metavar="N",
                        help="Directory depth that names a package for files under no "
                             "Python package (default: 2)")
    p_jank.add_argument("--recent", type=int, default=4, metavar="N",
                        help="How many of the latest periods count as recent (default: 4)")
    p_jank.add_argument("--top", type=int, default=15, metavar="N",
                        help="Rows per section of the text table (default: 15)")
    p_jank.add_argument("--format", choices=["text", "json"], default="text",
                        help="Output format (default: text)")
    p_jank.add_argument("--out", metavar="FILE", default=None,
                        help="Also write the jank.json document to FILE")
    p_jank.set_defaults(func=cmd_jank)

    # hypergumbo split-suggest (ADR-0068)
    p_split = sub.add_parser(
        "split-suggest",
        help="Propose how to split one long source file into modules; moves nothing",
        description=(
            "Propose parts for one file from the survey's edges between the file's\n"
            "own definitions: what calls, constructs or names what stays together.\n"
            "Hubs go to a facade or a base module; definitions with no same-file\n"
            "edge are placed by which outside files use them, and say so. Cycles\n"
            "between parts are reported with what they cost in the file's\n"
            "language, never merged. Moves nothing. Never runs a survey itself."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_split.add_argument("file", metavar="FILE",
                         help="The file to split, relative to the repository root")
    _add_path_argument(p_split)
    _add_input_argument(p_split, INPUT_HELP_DISCOVER_ONLY)
    p_split.add_argument("--min-part-lines", type=_nonneg_int_arg("--min-part-lines"),
                         default=200, metavar="N",
                         help="A group below N lines merges into the part it has most links with, "
                              "or stays in the file when it links to none (default: 200)")
    p_split.add_argument("--format", choices=["text", "json"], default="text",
                         help="Output format (default: text)")
    p_split.add_argument("--out", metavar="FILE", default=None,
                         help="Also write what is printed to FILE")
    p_split.set_defaults(func=cmd_split_suggest)

    # hypergumbo dead-code-maybe
    p_dead_code = sub.add_parser(
        "dead-code-maybe",
        help="Find potentially dead code unreachable from entrypoints",
        epilog=dead_code_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_dead_code)
    _add_input_argument(p_dead_code)
    p_dead_code.add_argument(
        "--format", choices=["text", "json"], default="text",
        help="Output format (default: text)",
    )
    p_dead_code.add_argument(
        "--seeds", choices=["production", "entrypoints", "tests", "exports", "all"],
        default=None,
        help="Seed set for reachability analysis (default: production = "
             "entrypoints + exported public API). 'entrypoints' is "
             "the strict entry-only view (also disclosed as a bucket under the "
             "default). 'exports' uses symbols with is_exported=True. 'all' "
             "combines entrypoints, tests, and exports. Omitting the flag prints "
             "a note and the entrypoint-only / test-only-reachable buckets.",
    )
    p_dead_code.add_argument(
        "--min-confidence", type=float, default=0.0,
        help="Minimum entrypoint confidence threshold (default: 0.0)",
    )
    p_dead_code.add_argument(
        "--exclude-annotated", action="store_true", default=False,
        help="Exclude candidates with decorators, annotations, or framework concepts "
             "(these are likely framework-registered, not linker gaps)",
    )
    p_dead_code.add_argument(
        "--exclude-exports", action="store_true", default=False,
        help="Exclude candidates whose is_exported=True "
             "(public API — reachable by external callers outside the analysis scope)",
    )
    p_dead_code.add_argument(
        "--cross-lang-threshold", type=int, default=3,
        help="Demote (exclude) candidates whose name "
             "appears in >= N other-language files — near-certain cross-language "
             "dispatch / missing-edge false positives (default: 3). Set <= 0 to "
             "disable the demoter.",
    )
    _add_minimal_argument(p_dead_code)
    p_dead_code.set_defaults(func=cmd_dead_code_maybe)

    # hypergumbo repeat-finder
    p_repeat = sub.add_parser(
        "repeat-finder",
        help="Find structurally-identical implementations (refactoring leads)",
    )
    _add_path_argument(p_repeat)
    _add_input_argument(p_repeat)
    p_repeat.add_argument(
        "--format", choices=["text", "json"], default="text",
        help="Output format (default: text)",
    )
    p_repeat.add_argument(
        "--min-complexity", type=int, default=2,
        help="Drop clone clusters whose (shared) cyclomatic complexity is below "
             "N as trivial noise (default: 2). Pass 1 to include straight-line "
             "clones (no branches).",
    )
    p_repeat.add_argument(
        "--include-tests", action="store_true", default=False,
        help="Also show test-only clone clusters (parametrized tests are "
             "structurally identical by design; hidden by default, counted in "
             "the summary).",
    )
    p_repeat.add_argument(
        "--include-unknown-complexity", action="store_true", default=False,
        help="Also show function and method clusters whose complexity was not "
             "measured (neither dropped as trivial nor headlined; hidden by "
             "default, counted in the summary).",
    )
    p_repeat.add_argument(
        "--limit", type=int, default=20,
        help="Max clusters to show in text output per section (default: 20; "
             "--format json always emits the full list).",
    )
    _add_minimal_argument(p_repeat)
    p_repeat.set_defaults(func=cmd_repeat_finder)

    # hypergumbo symbols
    symbols_epilog = """\
Examples:
  hypergumbo symbols                        # Show top 200 symbols by connectivity
  hypergumbo symbols --all                  # Show all symbols
  hypergumbo symbols -x                     # Exclude test files
  hypergumbo symbols --max-per-file 5       # Max 5 symbols per file
  hypergumbo symbols --max-per-file 3 --all # All files, 3 symbols each
  hypergumbo symbols --kind function        # Only functions
  hypergumbo symbols --kind file            # Surface file nodes (else hidden)
  hypergumbo symbols --language python      # Only Python symbols
  hypergumbo symbols --col-width 200        # Wider Symbol/File columns
  hypergumbo symbols --wrap                 # Wrap long names instead of truncating

By default (and with --all) low-value kinds are hidden from the connectivity
table — file/dependency/project/package nodes and CSS class/id/variable/
keyframes/media/font-face/markdown kinds. Request one of these explicitly with
`--kind <k>` (e.g. `--kind file`, `--kind variable`) to surface it.

Output: Rich table with columns Symbol, Kind, In (in-degree), Out (out-degree),
Deg (total degree), File. Symbol and File columns default to 60 / 80 chars
(use --col-width to override, --wrap to fold long content across lines).
Sorted by file connectivity (hottest files first), then filename, then degree.

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_symbols = sub.add_parser(
        "symbols",
        help="List symbols with connectivity (in-degree, out-degree)",
        epilog=symbols_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_symbols)
    _add_input_argument(p_symbols)
    p_symbols.add_argument(
        "-x", "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="Exclude symbols from test files",
    )
    p_symbols.add_argument(
        "--max-per-file",
        type=int,
        default=None,
        dest="max_per_file",
        metavar="N",
        help="Maximum symbols to show per file (prevents file domination)",
    )
    p_symbols.add_argument(
        "--kind",
        default=None,
        help=(
            "Filter by symbol kind (e.g., function, class, method). Low-value "
            "kinds hidden by default (file, variable, package, CSS/markdown "
            "kinds) are surfaced when requested explicitly, e.g. --kind file"
        ),
    )
    p_symbols.add_argument(
        "--language",
        default=None,
        help="Filter by language (e.g., python, javascript)",
    )
    p_symbols.add_argument(
        "--limit",
        type=int,
        default=200,
        help="Maximum number of symbols to show (default: 200)",
    )
    p_symbols.add_argument(
        "--all",
        action="store_true",
        dest="all",
        help=(
            "Show all symbols (ignore --limit). Low-value kinds are still "
            "hidden unless requested via --kind"
        ),
    )
    p_symbols.add_argument(
        "--col-width",
        type=int,
        default=None,
        dest="col_width",
        metavar="N",
        help=(
            "Width (chars) for Symbol and File columns. Default: 60 / 80. "
            "Capped at 1000."
        ),
    )
    p_symbols.add_argument(
        "--wrap",
        action="store_true",
        dest="wrap",
        help=(
            "Wrap long names/paths across lines instead of truncating "
            "with an ellipsis."
        ),
    )
    _add_minimal_argument(p_symbols)
    p_symbols.set_defaults(func=cmd_symbols)

    # hypergumbo compact
    compact_epilog = """\
Examples:
  hypergumbo compact --input hg.json --out hg.compact.json
  hypergumbo compact --input hg.json --max-symbols 50 --coverage 0.9
  hypergumbo compact --input hg.json --no-connectivity

Converts an existing survey to compact form with:
- Top symbols selected as a 'connected core' by default (connectivity-aware,
  so the crop is a usable graph); pass --no-connectivity for centrality-ranked
- Summary of omitted symbols (bag-of-words, path patterns, kinds)
- Induced subgraph edges (only edges between included symbols)

Useful for post-processing large surveys into LLM-friendly formats
without re-running the full analysis."""

    p_compact = sub.add_parser(
        "compact",
        help="Convert a survey to compact form with coverage-based truncation",
        epilog=compact_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_compact.add_argument(
        "--input",
        required=True,
        metavar="FILE",
        help="Input survey JSON file (required)",
    )
    p_compact.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="Output file (default: print to stdout)",
    )
    p_compact.add_argument(
        "--max-symbols",
        type=_positive_int_arg("--max-symbols"),
        default=100,
        dest="max_symbols",
        help="Maximum symbols to include (default: 100)",
    )
    p_compact.add_argument(
        "--min-symbols",
        type=_nonneg_int_arg("--min-symbols"),
        default=10,
        dest="min_symbols",
        help="Minimum symbols to include (default: 10)",
    )
    p_compact.add_argument(
        "--coverage",
        type=_unit_interval_arg("--coverage"),
        default=0.8,
        help="Target centrality coverage 0.0-1.0 (default: 0.8)",
    )
    p_compact.add_argument(
        "--connectivity",
        action="store_true",
        dest="connectivity",
        default=True,
        help="'connected core': connectivity-aware selection that bridges "
             "disconnected entrypoints (the DEFAULT; retained as an explicit "
             "no-op because it shipped in v7.0.0)",
    )
    p_compact.add_argument(
        "--no-connectivity",
        action="store_false",
        dest="connectivity",
        help="centrality-ranked (most-important-first) selection, matching "
             "the sketch",
    )
    p_compact.set_defaults(func=cmd_compact)

    # hypergumbo io-boundaries
    io_boundaries_epilog = """\
Examples:
  hypergumbo io-boundaries .                          # Production-only IO map
  hypergumbo io-boundaries . --include-tests          # Also include test files
  hypergumbo io-boundaries . --format json            # JSON output (--json alias)
  hypergumbo io-boundaries . --input hg.json          # From existing analysis
  hypergumbo io-boundaries . --by-file                # Group by file
  hypergumbo io-boundaries . --boundary subprocess    # Filter to subprocess calls
  hypergumbo io-boundaries . --primitive os.execv     # Filter to specific primitive

Identifies call edges that reach I/O primitives (filesystem, network,
subprocess, environment) and groups them by boundary type. Test files
are excluded by default — pass --include-tests to see them.

Reading the output:
  [tier-N NAME]  The supply-chain tier of the code the call lands in:
                 1 first_party, 2 internal_dep, 3 external_dep, 4 derived.
                 `[tier-3 external_dep]` is a call into code outside the
                 repository: a dependency or the standard library.
  [HIGH RISK]    The call launches another program (subprocess boundary
                 only). A mark for triage, not a finding.
  I/O unknown    The external_potential bucket: calls into code that was not
                 analysed and that no catalogue row classifies. Their I/O is
                 unknown, not absent, so they are listed apart from the
                 total; --show-external-potential lists each call.
  The call shown is the one the catalogue classifies. A call on an object
  whose type the analysis could not determine is not classified, so a server
  may appear where its socket is set up (accept, createServer) and not at
  each later read.

A --boundary or --primitive value that names nothing exits 2 and says what
it could have been; an empty result therefore means no such call was found.

  hypergumbo verify-claims --show boundaries   What each boundary type means
  hypergumbo catalog-inventory                 Which languages have an I/O
                                               catalogue, and which are partial
  hypergumbo explain NAME                      Who calls NAME (`slice` writes a
                                               JSON subgraph for tools)"""

    p_io = sub.add_parser(
        "io-boundaries",
        help="Show every call that reaches the filesystem, network, subprocesses, the environment or IPC",
        epilog=io_boundaries_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_io)
    _add_input_argument(p_io)
    p_io.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text).",
    )
    p_io.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Alias for --format json (back-compat)",
    )
    p_io.add_argument(
        "--by-file",
        action="store_true",
        dest="by_file",
        help="Group output by source file instead of boundary type",
    )
    p_io.add_argument(
        "--boundary",
        default=None,
        metavar="TYPE",
        help="Filter to a specific boundary type (e.g., fs_write, subprocess)",
    )
    p_io.add_argument(
        "--primitive",
        default=None,
        metavar="NAME",
        help="Filter to a specific primitive (e.g., subprocess.run, os.execv)",
    )
    # Production-only is the default for io-boundaries (WI-sifif): test files
    # are noise for understanding production IO behavior and can hold most of
    # a boundary's chains. `--exclude-tests` is kept as a no-op for backward
    # compatibility with users/scripts already passing it; `--include-tests`
    # shows everything.
    p_io.add_argument(
        "-x",
        "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        default=True,
        help="(default behavior — kept for backward compatibility)",
    )
    p_io.add_argument(
        "--include-tests",
        action="store_false",
        dest="exclude_tests",
        help=(
            "Include I/O boundary chains originating from test files "
            "(default: production-only)"
        ),
    )
    # The `external_potential` bucket dominates display on large repos
    # (WI-mibag). Suppress it from the default text-output view; JSON output continues to
    # include it unconditionally for downstream tools / agents.
    # `--boundary external_potential` overrides the suppression too
    # since targeted filtering is its own opt-in.
    p_io.add_argument(
        "--show-external-potential",
        action="store_true",
        dest="show_external_potential",
        default=False,
        help=(
            "Include the `external_potential` bucket in text output "
            "(hidden by default since it tends to dominate the per-"
            "primitive view; JSON output and `--boundary "
            "external_potential` always include it)."
        ),
    )
    _add_io_catalogue_flags(p_io)
    _add_minimal_argument(p_io)
    p_io.set_defaults(func=cmd_io_boundaries)

    # hypergumbo verify-claims
    p_config = sub.add_parser(
        "config",
        help="Show per-language configuration (dataflow, IO, taint, function summaries)",
        epilog=(
            "`config` prints the built-in per-language analysis configuration "
            "(dataflow patterns, I/O primitives, function summaries) that ships "
            "with hypergumbo for the named LANGUAGE. Its security section says "
            "how far verify-claims follows a value in that language (the value "
            "walk, the call path only, or not at all) and lists the taint "
            "sources, sinks and sanitizers loaded for it. It does not analyze a "
            "repository or read a behavior-map substrate, so it accepts neither "
            "a path nor `--input` (unlike the analysis subcommands)."
        ),
    )
    p_config.add_argument(
        "language",
        help="Language name (e.g., go, python, java, rust)",
    )
    p_config.add_argument(
        "--format",
        choices=["json", "yaml", "text"],
        default="text",
        help="Output format (default: text)",
    )
    p_config.set_defaults(func=cmd_config)

    p_init_catalogs = sub.add_parser(
        "init-catalogs",
        aliases=["init-catalogues"],
        help="Create your catalogue home and seed the community overlays "
             "into it",
        epilog=(
            "Creates $XDG_CONFIG_HOME/hypergumbo/ with one <family>.d/ "
            "directory per user-extensible catalogue family, and seeds the "
            "shipped community overlays into io_primitives.d/ so you can edit "
            "them.\n"
            "\n"
            "SEED, NEVER COPY. The base catalogues are NOT written here — they "
            "stay inside hypergumbo and keep updating with it, and what lands "
            "in your directory are deltas layered on top. A full copy would "
            "mean the next release's rows never reach you, silently.\n"
            "\n"
            "Nothing is created unless you run this. Re-running never "
            "overwrites a file you have edited; it reports it as kept.\n"
            "\n"
            "You do NOT need this to get the community overlays: they already "
            "load from the wheel by default, and every run that uses them says "
            "so on stderr. This exists so you can override or extend them.\n"
            "\n"
            "On a machine with a ~/hypergumbo checkout, an interactive run "
            "(text output, stdin a terminal) also offers once to place EXAMPLE "
            "repo-tier overlay files in ~/hypergumbo/.hypergumbo-examples; the "
            "answer is recorded and the offer is not made again."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_init_catalogs.add_argument(
        "--home",
        default=None,
        help="Write to this directory instead of $XDG_CONFIG_HOME/hypergumbo",
    )
    p_init_catalogs.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_init_catalogs.set_defaults(func=cmd_init_catalogs)

    p_cat_inv = sub.add_parser(
        "catalog-inventory",
        aliases=["catalogue-inventory"],
        help="Show what this installation knows: catalogue families, what you "
             "may extend, and per-language status",
        epilog=(
            "The 156 YAML files under hypergumbo are the substance of what it "
            "knows — which I/O primitives it recognises, which framework "
            "conventions it enriches, which taint sources it trusts. This "
            "reports what THIS installation carries.\n"
            "\n"
            "It answers four questions: what is loaded right now (including "
            "community overlays and your own rows); which families you may "
            "extend and where your file goes; whether your language has a "
            "catalogue at all and whether it is finished; and what each family "
            "changes, so a row count is not the only answer to 'why should I "
            "care'.\n"
            "\n"
            "Distinct from `catalog`, which lists the languages and frameworks "
            "hypergumbo can ANALYSE. This one is about the DATA behind that."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_cat_inv.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_cat_inv.add_argument(
        "--guide",
        action="store_true",
        help=(
            "Print the catalogue guide and exit: every catalogue family, "
            "which you may extend and where your files go, the tiers "
            "(shipped, community, yours) and how to add a row. The same page "
            "as docs/CATALOGUES.md in the repository, rendered from this "
            "installation."
        ),
    )
    p_cat_inv.set_defaults(func=cmd_catalog_inventory)

    verify_claims_epilog = """\
Claims file format (YAML):

  claims:
    - id: SC-001                  # required: unique identifier
      text: No network sends      # required: human-readable description
      constraint:                 # one of two constraint shapes:
        # (a) boundary constraint:
        boundary: net_send        #   a value from the list below
        must_not_exist: true      #   or max_chains: N
        # (b) taint-flow constraint:
        # taint_flow:
        #   source_taint: untrusted_input
        #   prohibited_sink_zone: host_fs

A boundary constraint counts chains: a chain is one function's call to one
I/O primitive of that type (`hypergumbo io-boundaries --boundary TYPE`
counts them per primitive). `must_not_exist: true` holds when there are none; `max_chains:
N` holds when there are N or fewer. Give one of the two: a claim with
neither (or with `must_not_exist: false` alone) checks nothing and ends
`inconclusive`. A taint-flow constraint holds when no value carrying
`source_taint` reaches a call in `prohibited_sink_zone` without passing a
sanitizer. Sanitizers come from catalogue files (below); the key
`allowed_sanitizers:` is accepted for older claims files and not read.

""" + _verify_claims_boundary_vocabulary_help() + """
A top-level `extra_catalogs:` key may name extra catalogue files --
`io_primitives`, `sources`, `sinks`, `sanitizers` (see --io-primitives and
--taint-sources/--taint-sinks/--taint-sanitizers). Your persistent
taint model belongs in $XDG_CONFIG_HOME/hypergumbo/taint_sources.d/,
taint_sinks.d/ and taint_sanitizers.d/; `hypergumbo catalog-inventory
--guide` prints the catalogue guide.

@@TAINT-VOCABULARY@@

The claims file is validated up front: a malformed YAML, an unexpected
shape, an unknown field name, a field of the wrong type, or a boundary value
outside the vocabulary above produces a clear error and exit code 2 (not a
silent pass).

Exit codes: 0 = all confirmed; 1 = at least one violated; 2 = bad input
(a claims file or --input map that is missing, unreadable, invalid or holds
no claims, a catalogue that does not load, a bad argument), reported before
any verdict; 3 = at least one `confirmed_with_caveats` (and none violated or
inconclusive); 4 = at least one inconclusive (and none violated). When
verdicts differ, violated wins, then inconclusive, then caveats. Every
command shares five more: 70 = internal error (a bug in hypergumbo); 74 = a
condition of the machine stopped the run (the disk is full, a quota is
exceeded, the file system is read-only, a permission is refused); 75 = out
of memory (the run stopped below HYPERGUMBO_MIN_MEMORY_MB of headroom, or an
allocation failed; nothing was checked); 130 = interrupted (Ctrl-C); 141 =
broken pipe (the reader of stdout went away).

Exit 4 is not a pass: the claim was not checked, so a clean result on it
says nothing. The verdict says why after `NOT CONFIRMED:`, and the cause is
one of these:
  - the code calls into a library no catalogue row classifies (the commonest:
    hypergumbo's own rows cover the standard library, so `boto3.client(...)`
    is unexamined until a row says what it does). Declare its I/O in a file
    under $XDG_CONFIG_HOME/hypergumbo/io_primitives.d/ (`hypergumbo
    catalog-inventory --guide`, "Adding your own rows"); `hypergumbo
    init-catalogs` copies the shipped community rows there, which count once
    you delete a file's `provenance: community` line and so vouch for it;
  - a language in the repository has no I/O or taint catalogue, or its
    analyzer produced no calls (the run names it on stderr; `hypergumbo
    catalog-inventory` lists the languages covered);
  - the analysis found no calls at all (an empty path, or files no analyzer
    read);
  - the claim has no constraint it can check (see the claims file format).

@@EXIT-3@@

In every case the verdict names the entries or the sites, and the JSON envelope
carries them under each verdict's `caveats`.

A gate written `verify-claims ... || exit 1` therefore fails on exit 3 as well
as on 1 and 4. That is deliberate and fail-closed. Read 3 as "held, but here is
what I could not check" -- and decide per repository whether that is acceptable.
"""
    from .security_help import exit3_help

    verify_claims_epilog = verify_claims_epilog.replace(
        "@@EXIT-3@@", exit3_help())
    p_vc = sub.add_parser(
        "verify-claims",
        help="Verify security claims against I/O boundary map and taint flow",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=verify_claims_epilog,
    )
    from .security_help import (
        EPILOG_MARKER,
        SHOW_TOPIC_SUMMARY,
        install_lazy_epilog,
    )

    assert EPILOG_MARKER in verify_claims_epilog

    def _taint_vocabulary_help() -> str:
        from .security_help import taint_vocabulary_help

        return taint_vocabulary_help()

    # The taint block needs the taint catalogue, which nothing else loads at
    # start-up: built when this help is printed, never when the parser is.
    install_lazy_epilog(p_vc, _taint_vocabulary_help)
    p_vc.add_argument(
        "--claims",
        metavar="FILE",
        help=(
            "YAML file with security claims to verify. Required, except "
            "with --show."
        ),
    )
    p_vc.add_argument(
        "--show",
        nargs="?",
        const="",
        default=None,
        metavar="TOPIC",
        help=(
            "Print one of the documents that ship with hypergumbo and exit; "
            "needs no claims file, repository or network. TOPIC is one of: "
            + "; ".join(
                f"{topic} ({summary})"
                for topic, summary in SHOW_TOPIC_SUMMARY.items())
            + ". With no TOPIC, lists them."
        ),
    )
    _add_path_argument(p_vc)
    _add_input_argument(p_vc)
    p_vc.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text).",
    )
    p_vc.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Alias for --format json (back-compat)",
    )
    _add_io_catalogue_flags(
        p_vc,
        no_default_overlays_help=(
            "Do not load community catalogue rows: the community I/O "
            "overlays that ship with hypergumbo, any overlay declaring "
            "provenance: community, and the community taint and "
            "function-summary files. They are third-party rows "
            "hypergumbo distributes and discloses but does not vouch for; a "
            "verdict reached with them is disclosed as such."
        ),
    )
    p_vc.add_argument(
        "--taint-overlay",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "Load a shipped opt-in taint overlay for this run. Repeatable. "
            "An overlay describes one code base's conventions and is never "
            "loaded unless named: gecko_ipc treats a value read from a Gecko "
            "IPC message (ReadParam, ReadIPDLParam, ParamTraits<T>::Read) as "
            "an ipc_message source and a raw copy (memcpy, memmove, PodCopy) "
            "as a raw_memory_copy sink. `--show overlays` lists every "
            "shipped overlay with all its labels and zones; you cannot add "
            "one. Its rows are community rows (`hypergumbo catalog-inventory "
            "--guide`)."
        ),
    )
    p_vc.add_argument(
        "--taint-sources",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "A taint source YAML file or directory for this run. "
            "Repeatable. Entries whose (module, name, kind) matches an "
            "auto-derived or built-in source are overridden."
        ),
    )
    p_vc.add_argument(
        "--taint-sinks",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "A taint sink YAML file or directory for this run. "
            "Repeatable. Entries whose (module, name, kind) matches an "
            "auto-derived or built-in sink are overridden."
        ),
    )
    p_vc.add_argument(
        "--taint-sanitizers",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "A taint sanitizer YAML file or directory for this run. "
            "Repeatable. User sanitizers concatenate onto the built-in "
            "list."
        ),
    )
    p_vc.add_argument(
        "--brief",
        action="store_true",
        help=(
            "Shorter text output: verdicts, the route of each flow and any "
            "catalogue row of yours that matched nothing. Leaves out the "
            "data-flow coverage and catalogue notes (one line says so) and "
            "prints a reason or caveat shared by several claims once. No "
            "effect on --format json or on the exit code."
        ),
    )
    p_vc.add_argument(
        "--include-non-production-sources",
        action="store_true",
        help=(
            "Count taint flows whose SOURCE is test, fixture or migration "
            "code against taint claims. Off by default: a test "
            "that opens a listener is not a network-exposure finding about "
            "the product, and one such flow is enough to make a whole claim "
            "'violated'. Excluded "
            "flows are always disclosed per-verdict in 'excluded_flows', "
            "never silently dropped."
        ),
    )
    _add_minimal_argument(p_vc)
    p_vc.set_defaults(func=cmd_verify_claims)

    # Assign subcommands to groups for help formatting
    # Core analysis commands (group_order=0) - ordered by suborder
    core_cmds = ["sketch", "survey", "slice", "search", "routes", "explain",
                 "catalog", "config", "test-coverage", "jank", "split-suggest",
                 "dead-code-maybe", "repeat-finder", "symbols", "compact",
                 "io-boundaries", "verify-claims"]
    for i, cmd in enumerate(core_cmds):
        _set_subparser_group(sub, cmd, "core", 0, suborder=i)

    # Extras/installation commands (group_order=1) - ordered by suborder
    extras_cmds = ["add-extras", "remove-extras", "build-grammars",
                   "install-gitleaks", "uninstall-gitleaks",
                   "install-embeddings", "uninstall-embeddings",
                   "install-backend", "install-rust-analyzer", "uninstall-rust-analyzer"]
    for i, cmd in enumerate(extras_cmds):
        _set_subparser_group(sub, cmd, "extras", 1, suborder=i)

    # Trust grants, the analysis cache and the catalogues (group_order=2).
    # Every subcommand is in a named group: one with none would be listed
    # under a heading made from an internal fallback name.
    trust_cmds = ["trust-backend", "trust-catalogues", "backend-agreement",
                  "cache-status", "cache-clear", "init-catalogs",
                  "catalog-inventory"]
    for i, cmd in enumerate(trust_cmds):
        _set_subparser_group(sub, cmd, "trust", 2, suborder=i)

    # Build metavar dynamically from the registered subparsers in their
    # declared group/suborder, so `hypergumbo --help` cannot silently omit a
    # subcommand the way a hardcoded string would (WI-zunos).
    sub.metavar = "{" + ",".join(
        name for name, _subparser, _group, _is_new_group
        in _get_subparsers_by_group(sub)
    ) + "}"

    return p


# Symbol kinds that are dependency declarations. Their kind axis is
# AXIS_PENDING (Cluster G — build/config-shape; audit-findings 0006); the set
# is forward-compatible because none of its values is scheduled for
# fold/rename.
_DEPENDENCY_KINDS = frozenset({"dependency"})


def _classify_symbols(
    symbols: list[Symbol],
    repo_root: Path,
    package_roots: set[Path],
    limits: "Limits | None" = None,
) -> None:
    """Apply supply chain classification to symbols in-place.

    Classifies each symbol's file path and updates supply_chain_tier
    and supply_chain_reason fields.  The classification is computed once
    per PATH and shared by every symbol in that file (WI-fojot): it reads
    the whole file, so per-symbol calls would re-read a file once per
    symbol.  Symbols that already have a tier
    set by a linker (e.g. npm_package with tier=3) are not reclassified
    — the linker's tier takes precedence.

    A dependency declaration (from Cargo.toml, package.json, ...) stands for
    the package it names (ADR-0041 §1). When an in-tree manifest of the same
    ecosystem publishes that name (``supply_chain.collect_in_tree_packages``:
    pyproject, npm, Composer, Cargo, Maven), the declaration carries the tier
    that manifest classifies to, so a declaration and the package node it
    names carry one tier (INV-kutub); otherwise it is tier 3 (EXTERNAL_DEP).
    ``sketch._run_analysis``'s fallback (no map) calls this too, so the two
    producers cannot disagree.

    When ``limits`` is supplied, ``classify_file`` failures (the
    default-fallback "outside repo" classification, or any uncaught
    ValueError from ``Path.relative_to``) are recorded into
    ``limits.supply_chain.classification_failures`` via
    ``Limits.add_classification_failure`` (INV-virik).
    """
    seen_failures: set[str] = set()
    classification_by_path: dict[str, FileClassification] = {}

    def _path_classification(rel_path: str) -> FileClassification:
        classification = classification_by_path.get(rel_path)
        if classification is None:
            classification = classify_file(
                repo_root / rel_path, repo_root, package_roots,
            )
            classification_by_path[rel_path] = classification
        return classification

    # The in-tree packages a dependency declaration may name (INV-kutub,
    # ADR-0041 §1). Empty on a repo with no such manifest -> every declaration is
    # tier 3.
    in_tree = collect_in_tree_packages(repo_root)
    for symbol in symbols:
        # supply_chain_tier names supply-chain DISTANCE only (INV-bonup,
        # ADR-0041 §1). Skip symbols already deliberately classified, and give
        # a synthetic protocol stand-in (a truthy `protocol_origin` field — the
        # canonical ADR-0031 "not a real host-file callable" signal) only its
        # file's distance (below). Keying on that marker rather than on a
        # borrowed tier keeps mechanism out of the distance axis.
        #
        # A protocol stand-in at tier 1 takes its FILE'S DISTANCE (WI-zuzud).
        # Skipping stand-ins would assign them no distance at all, so a
        # stand-in would keep tier 1 even in a minified bundle the tier filter
        # removes around it. And some linkers pass a DESCRIPTIVE reason
        # ("message dispatch handler", "synthetic IPC bridge node";
        # crypto_flow passes tier=1 outright), which marks the node classified
        # (WI-lidig) without anyone having measured a distance. Distance is a
        # property of the path, so the path decides, and the linker's reason is kept with the path's beside
        # it. A linker that stamps a real tier other than 1 (js_module's npm
        # packages at 3) knows something the path does not, and keeps it. Only
        # the tier and reason change: the per-file flags (is_test_file and the
        # rest) describe a file's own symbols, and nothing has reviewed what
        # they would change on a stand-in. A stand-in with no path has no
        # distance to take.
        if symbol.protocol_origin:
            if symbol.path and symbol.supply_chain_tier == 1:
                classification = _path_classification(symbol.path)
                symbol.supply_chain_tier = classification.tier.value
                reason = symbol.supply_chain_reason
                if not reason:
                    symbol.supply_chain_reason = classification.reason
                elif classification.reason not in reason:
                    symbol.supply_chain_reason = f"{reason}; {classification.reason}"
                symbol.supply_chain_classified = True
            continue
        # "Already classified" is an explicit flag (WI-lidig), not inferred
        # from the default tier 1 with an empty (free-text) reason.
        if symbol.supply_chain_classified:
            continue
        symbol.supply_chain_classified = True
        # A dependency declaration takes the tier of the package it names:
        # an in-tree package's manifest classification, else tier 3.
        if symbol.kind in _DEPENDENCY_KINDS:
            manifests = in_tree.manifests_named_by(
                symbol.path, symbol.name or "", symbol.qualified_name,
            )
            if manifests:
                # Two in-tree manifests can publish one name (a package and a
                # vendored copy of it): the nearest, then the first by path.
                tier, manifest = min(
                    (_path_classification(m).tier.value, m) for m in manifests
                )
                symbol.supply_chain_tier = tier
                symbol.supply_chain_reason = (
                    f"declares in-tree package {symbol.name} ({manifest})"
                )
            else:
                symbol.supply_chain_tier = 3
                symbol.supply_chain_reason = "dependency declaration (external)"
                # A manifest declaration is the most direct evidence of the
                # declaration relationship, and it names what it is fetched
                # from (INV-fuhin). Without the stamps supply_chain_summary
                # would count every declaration under ``unknown`` for both
                # keys. An in-tree sibling (above) is not
                # an external dependency and gets neither.
                symbol.meta = {
                    **(symbol.meta or {}),
                    "directness": "direct",
                    "ecosystem": declaration_ecosystem(symbol.path, symbol.name or ""),
                }
            continue
        # classify_file is a function of the PATH (it stats and reads the
        # whole file), so it runs once per path, not once per symbol — a file
        # with N symbols is read once, not N times (WI-fojot).
        classification = _path_classification(symbol.path)
        symbol.supply_chain_tier = classification.tier.value
        symbol.supply_chain_reason = classification.reason
        symbol.is_test_file = classification.is_test
        symbol.is_example_file = classification.is_example
        symbol.is_config_file = classification.is_config
        symbol.is_generated_file = classification.is_generated
        # Fold in modifier-derived export signal (WI-zimum). The analyzer
        # may have already set Symbol.is_exported at extraction time
        # (Python ``__all__``; the TS/JS ``export`` keyword); this step additionally picks up modifier-
        # based signals for Go ("exported"), Rust ("pub"/"pub(...)"),
        # and languages that emit "public" via visibility_from_modifiers.
        # An export modifier is a positive signal and fills the field; its
        # ABSENCE is not (INV-kubup). Resolving every unobserved record to
        # False would read downstream as "measured, not public API" for the
        # many analyzers that have no rule.
        if is_exported_from_modifiers(symbol.modifiers):
            symbol.is_exported = True
        # A fall-through to the "outside repo" default-bucket classification
        # means the path didn't match ANY tier policy. Record it as a
        # classification failure so consumers can see the gap in the
        # limits.supply_chain.classification_failures list (INV-virik).
        if limits is not None and "outside repo" in classification.reason:
            if symbol.path not in seen_failures:
                seen_failures.add(symbol.path)
                limits.add_classification_failure(
                    path=symbol.path,
                    reason=classification.reason,
                )


def _make_ecosystem_classifier() -> Callable[[str, str], Optional[str]]:
    """Build the ADR-0041 §3 ecosystem classifier for boundary nodes.

    Returns a callable ``(language, module) -> 'stdlib' | 'third_party' | None``
    backed by the single-source language stdlib catalog
    (``io_boundary.load_catalog`` / ``IoBoundaryCatalog.is_stdlib_module`` — the
    same catalog the io-boundary closed-world gates consume, per ADR-0041 §3's
    single-source constraint). Returns ``None`` when the language has no
    enumerated stdlib, so an unmatched module is never mislabelled
    ``third_party`` on a language whose stdlib set we don't know. Catalogs are
    loaded lazily and cached per language.

    The predicate itself is :func:`io_boundary.module_ecosystem` (WI-pogar):
    ``verify_claims`` asks the same question of raw edges, and one home keeps
    the node stamp and the verdict's "untraced dependency" wording from
    disagreeing about a module.
    """
    from .io_boundary import load_catalog, module_ecosystem
    cache: Dict[str, Any] = {}

    def classify(language: str, module: str) -> Optional[str]:
        if language not in cache:
            cache[language] = load_catalog(language)
        return module_ecosystem(cache[language], module)

    return classify


# Directory names matching DERIVED_PATH_PATTERNS (supply_chain.py). These are
# build/cache artifact dirs that discovery gitignore-excludes BEFORE the tier-4
# derived classifier runs, so they never surface in derived_skipped without the
# dedicated scan below (WI-jafoz). Kept in sync with the directory-name half of
# each DERIVED_PATH_PATTERNS entry. Generated output recognised by its tool
# (``dist``/``build``/``out``/``target`` ...) is found by content instead.
_DERIVED_DIR_NAMES = frozenset(
    {
        ".next",
        ".nuxt",
        ".output",
        ".svelte-kit",
        ".build",
        "__pycache__",
    }
)


def _find_derived_skipped(repo_root: Path) -> list[str]:
    """Enumerate files under derived-artifact directories present on disk but
    excluded from analysis.

    ``discovery`` prunes caches such as ``__pycache__`` by name
    (``DEFAULT_EXCLUDES``) and installed dependencies and tool-written build
    output (node_modules, dist, build) by content (``match_content_rule``)
    *before* the tier-4 derived classifier (``supply_chain.classify_file``), so derived dirs are
    skipped silently and, without this scan, ``derived_skipped`` would read
    ``{files: 0, paths: []}`` even when the repo plainly contains them
    (WI-jafoz). This scan gives an honest "what did we ignore" accounting: it walks the tree directly, matching the
    same ``DERIVED_PATH_PATTERNS`` the classifier uses, while pruning the
    dependency/VCS excludes so we neither descend into huge dep trees nor
    misattribute a dependency's *own* build output as the project's.

    Generated output recognised by its tool (discovery's build-output
    content rules -- ``target/`` beside ``Cargo.toml``, ...) is a derived root
    too, found by the same ``match_content_rule`` that pruned it.

    Returns sorted repo-relative POSIX paths of every file beneath a derived
    directory.
    """
    import re

    from .discovery import manifest_walk_skip, match_content_rule

    derived_res = [re.compile(p) for p in DERIVED_PATH_PATTERNS]
    # Prune dep/VCS/cache dirs (so we don't walk or misattribute them) but keep
    # the derived dirs themselves so the walk can reach and record them.
    # Dependency directories (``node_modules``/``vendor`` by name, installed
    # dependency source and content-conditioned build output by content) are
    # pruned too: their build output is a dependency's, not the project's.
    prune = {d for d in manifest_walk_skip() if d not in _DERIVED_DIR_NAMES}
    skipped: list[str] = []
    for dirpath, dirnames, _filenames in os.walk(repo_root):
        rel = os.path.relpath(dirpath, repo_root)
        rel_norm = "" if rel == "." else rel.replace(os.sep, "/") + "/"
        rule = match_content_rule(Path(dirpath)) if rel_norm else None
        is_output = rule is not None and not rule.is_installed_dep
        if is_output or (rel_norm and any(r.search(rel_norm) for r in derived_res)):
            # Derived root: record every file beneath it, then stop the outer
            # walk from descending (the nested walk already covered it).
            for sub_dp, _sub_dn, sub_files in os.walk(dirpath):
                sub_rel = os.path.relpath(sub_dp, repo_root).replace(os.sep, "/")
                skipped.extend(sub_rel + "/" + f for f in sub_files)
            dirnames[:] = []
            continue
        dirnames[:] = [
            d for d in dirnames
            if d not in prune and not _is_installed_dir(Path(dirpath) / d)
        ]
    return sorted(skipped)


def _is_installed_dir(path: Path) -> bool:
    """Installed dependency source (a content rule with packages). Its own
    build output is a dependency's, so the derived scan never enters it."""
    from .discovery import match_content_rule

    rule = match_content_rule(path)
    return rule is not None and rule.is_installed_dep


def _compute_supply_chain_summary(
    symbols: list[Symbol],
    derived_paths: list[str],
    installed_deps_skipped: Optional[Dict[str, Any]] = None,
    generated_output_skipped: Optional[Dict[str, Any]] = None,
    vcs_ignored_skipped: Optional[Dict[str, Any]] = None,
    declared_test_inputs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute supply chain summary from classified symbols.

    Returns a dict with counts per tier plus the four exclusion-disclosure
    buckets and ``vendored_analysed`` (ADR-0004 point 3a: tier-3 vendored
    directories analysed but not summarised, WI-pasan):
    ``derived_skipped``, ``installed_deps_skipped`` (ADR-0004
    §"Installed dependency source" -- ``discovery.installed_deps_summary``'s
    ``{dirs, packages, entries}``, empty when nothing was skipped),
    ``generated_output_skipped`` (point 7 --
    ``discovery.generated_output_summary``'s ``{dirs, entries}``) and
    ``vcs_ignored_skipped`` (point 9 -- ``discovery.vcs_ignored_summary``'s
    ``{paths, entries}``). ``declared_test_inputs`` (point 10 --
    ``declared_test_inputs.declared_summary``'s ``{config, setting, dirs,
    files}``) is present only when the repository has a ``.hypergumbo.toml``:
    absent means no config, ``dirs: []`` a config that declares none. Tier-3
    (external_dep) carries two sub-buckets counting its symbols by ``meta``
    provenance stamps: ``ecosystem`` (ADR-0041 §3: stdlib / third_party / unknown)
    and ``directness`` (ADR-0041 §2: direct / transitive / undeclared / unknown).
    """
    # Count unique files and symbols per tier
    tier_files: Dict[int, set[str]] = {1: set(), 2: set(), 3: set(), 4: set()}
    tier_symbols: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
    # ADR-0041 §3: sub-bucket tier-3 externals by ecosystem provenance class.
    ecosystem_counts: Dict[str, int] = {}
    # ADR-0041 §2 (WI-bojok): mirror that sub-bucket for the `directness` meta key
    # (direct / transitive / undeclared) so the otherwise write-only stamp gets a
    # report-only reader. Tier-3 nodes outside the manifest-backed languages carry
    # no directness key → "unknown", exactly as ecosystem does.
    directness_counts: Dict[str, int] = {}

    for symbol in symbols:
        tier = symbol.supply_chain_tier
        # The per-tier `files` count is the number of distinct kind=='file'
        # node paths for that tier (WI-mutuv). Counting paths from *all* tier
        # nodes would double-count function paths and, worse, fold in
        # external_symbol nodes whose path is the ``<external>`` sentinel —
        # phantom "files" that no file node backs. `symbols` still counts every
        # node of the tier.
        if symbol.kind == "file":
            tier_files[tier].add(symbol.path)
        tier_symbols[tier] += 1
        if tier == 3:
            eco = (symbol.meta or {}).get("ecosystem") or "unknown"
            ecosystem_counts[eco] = ecosystem_counts.get(eco, 0) + 1
            direct = (symbol.meta or {}).get("directness") or "unknown"
            directness_counts[direct] = directness_counts.get(direct, 0) + 1

    tier_names = {1: "first_party", 2: "internal_dep", 3: "external_dep"}

    summary: Dict[str, Any] = {}
    for tier, name in tier_names.items():
        summary[name] = {
            "files": len(tier_files[tier]),
            "symbols": tier_symbols[tier],
        }
    # Attach the ecosystem breakdown to the external_dep tier (sorted for
    # deterministic output).
    summary["external_dep"]["ecosystem"] = dict(sorted(ecosystem_counts.items()))
    summary["external_dep"]["directness"] = dict(sorted(directness_counts.items()))

    # Cap derived_skipped paths at 10
    summary["derived_skipped"] = {
        "files": len(tier_files[4]) + len(derived_paths),
        "paths": derived_paths[:10],
    }
    summary["installed_deps_skipped"] = installed_deps_skipped or {
        "dirs": 0, "packages": 0, "entries": [],
    }
    summary["generated_output_skipped"] = generated_output_skipped or {
        "dirs": 0, "entries": [],
    }
    summary["vcs_ignored_skipped"] = vcs_ignored_skipped or {
        "paths": 0, "entries": [],
    }
    if declared_test_inputs is not None:
        summary["declared_test_inputs"] = declared_test_inputs
    # ADR-0004 point 3a (WI-pasan): committed vendored code was analysed but
    # left out of the summaries, so say which directories.
    summary["vendored_analysed"] = vendored_analysed_summary(symbols)

    return summary


# ---------------------------------------------------------------------------
# Handler slices (WI-sihok): per-route-handler forward slices emitted by `survey`
# ---------------------------------------------------------------------------

# Default cap on per-handler forward slices written alongside the behavior
# map. Matches the philosophy of the budget tiers (survey.4k/16k/64k.json):
# bounded output without requiring manual selection. Users with more
# handlers can raise the cap via --max-handler-slices or consult
# <stem>.slices/slice.handler.index.json for the overflow list.
_DEFAULT_MAX_HANDLER_SLICES = 25

# Forward-slice parameters for per-handler slices, matching the top-entry
# forward-slice tuning in scripts/bakeoff-deep (hub threshold: WI-sivun).
_HANDLER_SLICE_MAX_HOPS = 10
_HANDLER_SLICE_MAX_FILES = 200
_HANDLER_SLICE_HUB_THRESHOLD = 100


def _is_route_symbol(symbol: Symbol) -> bool:
    """Return True if the symbol represents a route/handler.

    Delegates to the canonical accessor :func:`hypergumbo_core.routes.is_route`
    (WI-tosul / target-D): a route is either the ADR-0027 marker
    (``meta.framework_role == 'route'``, e.g. Go) or a ``concept == 'route'``
    entry (framework-YAML enrichment, e.g. FastAPI ``@app.get``).
    """
    return is_route(symbol)


def _is_route_marker(symbol: Symbol) -> bool:
    """Return True for a framework-materialized route *marker* node.

    A route marker (``meta.framework_role == "route"``, e.g. an analyzer's
    standalone ``GET:/health:route`` node) is a registration stub with
    essentially no outbound edges — distinct from the concept-enriched
    *function* handler (matched via ``meta.concepts``), which carries the real
    call graph. When both map to the same ``(method, path)`` slice filename,
    preferring the non-marker keeps the informative slice instead of the
    degenerate marker one (INV-nubub).
    """
    return (symbol.meta or {}).get("framework_role") == "route"


def _extract_route_info(symbol: Symbol) -> dict[str, str] | None:
    """Pull (method, path) out of a route symbol's metadata.

    Returns None unless a complete ``(method, path)`` pair is available —
    downstream code uses the return value to decide whether to emit a
    route-qualified filename or a handler-name fallback. Delegates to the
    canonical accessor :func:`hypergumbo_core.routes.route_of` (marker-first:
    framework_role, then concept). The accessor normalizes the ``'WS'`` sentinel into
    ``protocol='websocket'``; this wrapper reconstructs the raw ``'WS'``
    method to preserve its established ``{method, path}`` contract.
    """
    info = route_of(symbol)
    if info is None:
        return None
    method = method_token(info)
    path = info["path"]
    if method and path:
        return {"method": str(method), "path": str(path)}
    return None


def _handler_slice_filename(symbol: Symbol, route_info: dict | None) -> str:
    """Build the filename for a handler slice.

    Preferred form is `slice.handler.<METHOD>.<path-sanitized>.json` when
    route metadata is available — (method, path) is framework-agnostic and
    globally unique in practice, which handler names are not. Falls back to
    `slice.handler.<handler-name>.json` when metadata is incomplete.
    """
    if route_info:
        method = _sanitize_filename_part(
            str(route_info["method"]).upper(), max_len=10
        )
        path_part = _sanitize_filename_part(str(route_info["path"]))
        return f"slice.handler.{method}.{path_part}.json"
    name_part = _sanitize_filename_part(symbol.name or "unnamed")
    return f"slice.handler.{name_part}.json"


def _emit_handler_slices(
    behavior_map: dict,
    all_symbols: list[Symbol],
    all_edges: list[Edge],
    repo_root: Path,
    out_dir: Path,
    max_handler_slices: int = _DEFAULT_MAX_HANDLER_SLICES,
    enabled: bool = True,
) -> list[Path]:
    """Emit one forward slice JSON per detected route handler (WI-sihok).

    Writes up to `max_handler_slices` files named
    `slice.handler.<METHOD>.<path>.json` to `out_dir`, plus a companion
    `slice.handler.index.json` that lists *every* detected handler — the
    emitted ones and any dropped by the cap — so LLM/agent consumers can
    discover what is available and what to re-derive on demand. Returns the
    list of written paths (handler slices + index file).

    Detection matches cmd_routes (concept=route OR meta.framework_role=route) and excludes
    test-file handlers. Handlers are deduplicated by symbol id; when the
    same id is registered under multiple routes, all registrations appear
    in the emitted file's meta.routes list. Slice parameters mirror the
    forward-slice tuning in ``scripts/bakeoff-deep``.

    When `enabled=False`, returns an empty list without touching the
    filesystem — the caller opts out via --no-handler-slices.
    """
    if not enabled:
        return []

    from .slice import AmbiguousEntryError, SliceQuery, slice_graph

    # Step 1: collect route symbols, excluding test-file handlers. Order is
    # preserved from all_symbols, which run_survey passes in emission order
    # (not ranked), so the cap keeps the first handlers emitted.
    handlers: list[Symbol] = []
    for sym in all_symbols:
        if not _is_route_symbol(sym):
            continue
        if sym.path and _is_test_node(sym.path, sym.meta):
            continue
        handlers.append(sym)

    # Step 2: group by symbol id so a single handler registered under
    # multiple routes emits once with a merged routes list. Preserves the
    # insertion order.
    id_to_routes: dict[str, list[dict]] = {}
    id_order: list[str] = []
    id_to_symbol: dict[str, Symbol] = {}
    for h in handlers:
        if h.id not in id_to_routes:
            id_to_routes[h.id] = []
            id_order.append(h.id)
            id_to_symbol[h.id] = h
        info = _extract_route_info(h)
        if info and info not in id_to_routes[h.id]:
            id_to_routes[h.id].append(info)

    # Step 2b (INV-nubub): collapse distinct ids that resolve to the SAME
    # on-disk slice filename. The framework route marker
    # (meta.framework_role == "route", ~0 outbound edges) and the
    # concept-enriched function handler (the real call graph) for one
    # (method, path) are different ids but produce the same filename; grouping
    # by id alone would let both reach the write step, and the second writer
    # would silently clobber the first on disk, possibly leaving only the
    # degenerate marker slice. Keep ONE slice per filename -- prefer the non-marker so the
    # informative function slice wins -- and merge every colliding id's routes
    # into the survivor.
    fname_order: list[str] = []
    fname_to_symbol: dict[str, Symbol] = {}
    fname_to_routes: dict[str, list[dict]] = {}
    for hid in id_order:
        sym = id_to_symbol[hid]
        routes = id_to_routes[hid]
        primary = routes[0] if routes else None
        fname = _handler_slice_filename(sym, primary)
        if fname not in fname_to_routes:
            fname_order.append(fname)
            fname_to_symbol[fname] = sym
            fname_to_routes[fname] = list(routes)
            continue
        if _is_route_marker(fname_to_symbol[fname]) and not _is_route_marker(sym):
            fname_to_symbol[fname] = sym
        for info in routes:
            if info not in fname_to_routes[fname]:
                fname_to_routes[fname].append(info)

    # Pre-compute out-degree for the index file (gives consumers a quick
    # "how many callees does this handler have?" signal without re-scanning).
    out_degree: dict[str, int] = {}
    for e in all_edges:
        out_degree[e.src] = out_degree.get(e.src, 0) + 1

    user_out_mkdir(out_dir, parents=True, exist_ok=True)

    written: list[Path] = []
    index_entries: list[dict] = []

    for rank, fname in enumerate(fname_order):
        handler = fname_to_symbol[fname]
        handler_id = handler.id
        routes = fname_to_routes[fname]

        entry: dict = {
            "id": handler_id,
            "name": handler.name,
            "path": handler.path,
            "routes": routes,
            "out_degree": out_degree.get(handler_id, 0),
        }

        if rank >= max_handler_slices:
            entry["emitted"] = False
            entry["reason"] = (
                f"over cap ({max_handler_slices}); re-run with "
                f"hypergumbo slice --entry {handler_id}"
            )
            index_entries.append(entry)
            continue

        query = SliceQuery(
            entrypoint=handler_id,
            max_hops=_HANDLER_SLICE_MAX_HOPS,
            max_files=_HANDLER_SLICE_MAX_FILES,
            min_confidence=0.0,
            exclude_tests=True,
            exclude_utility=False,
            reverse=False,
            max_tier=None,
            language=None,
            hub_threshold=_HANDLER_SLICE_HUB_THRESHOLD,
            exclude_imports=True,
            dataflow=False,
        )
        try:
            result = slice_graph(all_symbols, all_edges, query)
        except AmbiguousEntryError:  # pragma: no cover - defensive: id is an exact match
            entry["emitted"] = False
            entry["reason"] = "ambiguous entry id"
            index_entries.append(entry)
            continue

        filename = fname  # the group key (one slice file per (method, path))
        out_path = out_dir / filename

        node_ids_set = set(result.node_ids)
        edge_ids_set = set(result.edge_ids)
        inline_nodes = select_dicts(
            behavior_map.get("nodes", []), ("id",), node_ids_set.__contains__,
        )
        inline_edges = select_dicts(
            behavior_map.get("edges", []), ("id",), edge_ids_set.__contains__,
        )

        # Append the spec-shape entry to behavior_map["features"] (index-only;
        # WI-bujim). Full denormalized slice content
        # (inline nodes/edges/meta) lives in the per-slice file written
        # below; features[] holds just IDs + query + summary so consumers
        # can discover what slices exist via the behavior map alone, and
        # diff across commits using the query-derived stable id.
        #
        # But keep a degenerate route *marker* (framework_role="route" whose
        # forward slice recovers nothing beyond itself) OUT of features[]
        # (WI-rijop) — it is a content-free twin of the real concept-handler
        # feature and would double-populate the array. The per-slice file and
        # index entry below are still written for completeness.
        if not (
            _is_route_marker(handler)
            and len(result.node_ids) <= 1
            and not result.edge_ids
        ):
            behavior_map.setdefault("features", []).append(result.to_dict())

        feature_dict = result.to_dict()
        feature_dict["nodes"] = inline_nodes
        feature_dict["edges"] = inline_edges
        feature_dict["meta"] = {
            "entry_kind": "handler",
            "routes": routes,
            "slice_params": {
                "max_hops": _HANDLER_SLICE_MAX_HOPS,
                "max_files": _HANDLER_SLICE_MAX_FILES,
                "hub_threshold": _HANDLER_SLICE_HUB_THRESHOLD,
                "exclude_tests": True,
                "exclude_imports": True,
            },
        }

        output = add_schema_envelope(
            {"feature": feature_dict},
            view="slice",
            schema_version=behavior_map.get("schema_version", "0.1.0"),
        )
        user_out_open_json_dump(out_path, output)

        entry["emitted"] = True
        entry["file"] = filename
        entry["node_count"] = len(result.node_ids)
        entry["edge_count"] = len(result.edge_ids)
        index_entries.append(entry)
        written.append(out_path)

    index_path = out_dir / "slice.handler.index.json"
    user_out_write(
        index_path,
        json.dumps(
            add_schema_envelope(
                {
                    "max_handler_slices": max_handler_slices,
                    "handlers": index_entries,
                },
                view="handler_slice_index",
                schema_version=behavior_map.get("schema_version", "0.1.0"),
            ),
            indent=2,
            sort_keys=True,
        )
    )
    written.append(index_path)
    return written


# _relativize_ir_paths lives in finalize.py (it is finalize sub-step 1's logic, run at
# Phase B below, again after the linkers, and as an idempotent backstop inside
# finalize()). Imported at the top.


# RCT-pinned surface — see tests/test_rct_public_api_pinned.py before changing parameter names or defaults.
_SurveyFn = TypeVar("_SurveyFn", bound=Callable[..., Any])


def _releases_file_index(fn: _SurveyFn) -> _SurveyFn:
    """Release the process-global file index on EVERY exit path of ``fn``.

    ``run_survey`` publishes its ``FileIndex`` through ``discovery.set_file_index``
    so every analyzer, linker and the file-anchor synthesis read one ``os.walk``.
    That index is process state scoped to one run. Cleared only on the normal
    return, a run that raised after indexing — the merge pass's
    ``UndeclaredProducerError`` refusal (ADR-0057 §10) is one such path —
    would leave its index behind, and the next ``run_all_analyzers`` in the
    same process would anchor another repository's files against the stale
    root (``relative_to`` raises). ``finally`` is the only shape that binds the
    index's lifetime to the call rather than to the happy path.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from hypergumbo_core.declared_test_inputs import (
            active_declaration, install_declaration,
        )
        from hypergumbo_core.discovery import (
            TraceDeps, set_active_trace_deps, set_file_index,
        )

        previous_declaration = active_declaration()
        try:
            return fn(*args, **kwargs)
        finally:
            set_file_index(None)
            # The --trace-deps policy the walk applied is scoped to the same
            # run as the index it shaped (ADR-0004 §"Installed dependency
            # source").
            set_active_trace_deps(TraceDeps(), None)
            # So are the declared test-input directories (ADR-0004 point 10):
            # the next analysis in this process, of another repository, must
            # not classify its files by this one's declaration.
            install_declaration(previous_declaration)

    return cast(_SurveyFn, wrapper)


def _has_route_concept(symbol: Symbol) -> bool:
    """Whether the symbol carries a ``concept=route`` from enrichment."""
    return any(
        isinstance(c, dict) and c.get("concept") == "route"
        for c in ((symbol.meta or {}).get("concepts") or [])
    )


def _record_post_pass(
    analysis_runs: list[dict[str, Any]],
    run: AnalysisRun,
    clock: PassClock,
    nodes_emitted: int,
    candidates: "list[Any]",
) -> None:
    """Record an orchestrator post-pass whether or not it emitted (WI-tivif).

    Appending the run only inside ``if <output>:`` would make a pass that
    ran and found nothing vanish from ``analysis_runs``, and no consumer
    could tell it from a pass that never ran. ``candidates`` is what
    the pass's scan FOUND (the construct it acts on), never what it emitted:
    the silence reason is the body's claim about it
    (:func:`pass_silence.silence_reason_for_candidates`).
    """
    clock.read().stamp(run)
    run.nodes_emitted = nodes_emitted
    if not nodes_emitted:
        run.silence_reason = silence_reason_for_candidates(candidates)
    analysis_runs.append(run.to_dict())


@_releases_file_index
@run_status.reports_run
def run_survey(
    repo_root: Path,
    out_path: Path | None = None,
    max_tier: int | None = None,
    max_files: int | None = None,
    max_file_bytes: int | None = None,
    compact: bool = False,
    coverage: float = 0.8,
    connectivity: bool = False,
    budgets: str | None = None,
    extra_excludes: list[str] | None = None,
    frameworks: str | None = None,
    include_docs: bool = False,
    include_sketch_precomputed: bool = True,
    progress: bool = True,
    enable_handler_slices: bool = True,
    max_handler_slices: int = _DEFAULT_MAX_HANDLER_SLICES,
    gzip_output: bool = False,
    no_sketch_fan_out: bool = False,
    reproducible: bool = False,
) -> list[Path]:
    """
    Run the behavior_map analysis for a repo and write JSON to out_path.

    Args:
        repo_root: Root directory of the repository
        out_path: Path to write the behavior map JSON. If None, defaults to
            ~/.cache/hypergumbo/<fingerprint>/results/<state_hash>/<analyzer_identity>/survey.json
        max_tier: Optional maximum supply chain tier (1-4). Symbols with
            tier > max_tier are filtered out. None applies the default, 3
            (derived tier-4 symbols are dropped).
        max_files: Optional maximum files per language analyzer. Every
            file an analyzer finds through ``discovery.find_files`` (or a
            finder that calls ``within_file_budget``) counts, manifests
            included; the first N are admitted and re-admitted on a second
            pass (WI-fomid). Linkers and the SCIP backends are not
            bounded.
        compact: If True, output compact mode with coverage-based truncation
            and bag-of-words summary of omitted items.
        coverage: Target centrality coverage for compact mode (0.0-1.0).
        connectivity: If True, use connectivity-aware selection for compact
            mode. Prioritizes nodes that bridge disconnected entrypoints,
            producing well-connected subgraphs instead of isolated high-centrality
            nodes. This function's own default is False (centrality-ranked
            selection, matching the sketch, per D12), but the CLI passes True
            by default (``--connectivity`` is the default and a no-op);
            ``--no-connectivity`` selects centrality-ranked selection.
        budgets: Token budget output specification. Comma-separated specs like
            "4k,16k,64k". Use "default" for DEFAULT_TIERS, "none" to disable.
            If None, defaults to generating DEFAULT_TIERS alongside full output.
        extra_excludes: Additional exclude patterns beyond DEFAULT_EXCLUDES.
            Applied to profile detection and to the run's file index, and,
            with no ``out_path``, part of the cache key. Use for excluding
            project-specific files like "*.json" or "vendor".
        frameworks: Framework specification (ADR-3aaa):
            - None: Auto-detect (default)
            - "none": Skip framework detection
            - "all": Check all frameworks for detected languages
            - "fastapi,celery": Only check specified frameworks
        include_docs: If True, include non-code node kinds in output. Default
            False drops what ``noise_filter.is_noise_symbol`` names: document
            sections, config tables and settings, CSS structural nodes and
            variables, bodyless property declarations (.properties, QML,
            objective-c), .gitignore patterns, requirements entries and npm
            run-scripts, to reduce degree-0 noise.
        include_sketch_precomputed: If True (default), pre-extract config_info
            and readme_description for fast sketch generation.
            Set False to skip this (avoids loading embedding model).
        progress: If True, show the run-status phase line (elapsed times) on
            stderr when it is a terminal (``run_status.reports_run``).
        reproducible: ``--reproducible``: content-derived run ids and fixed
            wall-clock fields, so two runs on one tree write the same bytes
            (``hypergumbo_core.reproducible``; finalize sub-step 7e).

    Returns:
        List of file paths for all generated artifacts (main output + tier files).
    """
    import sys

    _log_memory("start")

    # Default to cache directory if no explicit output path provided
    if out_path is None:
        from .sketch_embeddings import _get_results_cache_dir
        cache_dir = _get_results_cache_dir(repo_root, extra_excludes=extra_excludes)
        out_path = cache_dir / CANONICAL_SURVEY_FILENAME

    generated_files: list[Path] = []
    behavior_map = new_behavior_map(reproducible=reproducible)

    # Build a shared file index from a single os.walk() pass, read by the
    # analyzers, profile detection and linkers instead of each running its
    # own rglob() calls.
    from hypergumbo_core.discovery import (
        DEFAULT_EXCLUDES, FileIndex, format_generated_output_disclosure,
        format_installed_deps_disclosure, format_vcs_ignored_disclosure,
        format_vcs_unanswered_disclosure,
        generated_output_summary, installed_deps_summary, resolve_trace_deps,
        set_active_trace_deps, set_file_index, set_max_file_bytes,
        vcs_ignored_summary,
    )
    # ADR-0057 §5 (WI-hukuf): the arbitration policy is a preference in the
    # ADR-0045 config tiers. Resolved BEFORE any analysis so a bad `[merge]`
    # key fails fast, with the file and key named (exit 2), not after a run.
    from .arbitration import policy_from_config
    _config = _load_config_or_exit(repo_root)
    _arbitration_policy = policy_from_config(_config)
    # ADR-0004 point 10: the test-input directories this repository declares
    # in its .hypergumbo.toml classify as test code for every consumer of the
    # test predicates in this run. Installed even when empty, so nothing from
    # an earlier analysis in this process survives into this one; the
    # decorator restores the previous declaration on every exit path.
    from .declared_test_inputs import (
        declaration_for_repo, declared_summary, format_declared_disclosure,
        install_declaration,
    )
    from .user_config import project_config_path
    _project_config = project_config_path(repo_root)
    _has_project_config = _project_config.is_file()
    _declaration = declaration_for_repo(
        repo_root, _config.test_input_dirs,
        _project_config.name if _has_project_config else None,
    )
    install_declaration(_declaration)

    run_status.phase("Indexing files")
    combined_excludes = list(DEFAULT_EXCLUDES)
    if extra_excludes:
        combined_excludes.extend(extra_excludes)
    # ADR-0004 §"Installed dependency source": installed dependency source is
    # pruned by the walk unless --trace-deps / the trace_deps config key opts
    # into it; what was skipped is disclosed (stderr here, the sketch, and
    # supply_chain_summary.installed_deps_skipped).
    trace_deps = resolve_trace_deps(repo_root)
    set_active_trace_deps(trace_deps, repo_root)
    file_index = FileIndex.build(repo_root, excludes=combined_excludes)
    set_file_index(file_index)
    installed_deps_skipped = installed_deps_summary(
        file_index.installed_dep_roots, repo_root, trace_deps,
    )
    _deps_disclosure = format_installed_deps_disclosure(installed_deps_skipped)
    if _deps_disclosure:
        print(_deps_disclosure, file=sys.stderr)
    # ADR-0004 point 7: generated output is always pruned, so a wrong
    # exclusion would otherwise be invisible -- name what was pruned and why.
    generated_output_skipped = generated_output_summary(
        file_index.generated_output_roots, repo_root,
    )
    _output_disclosure = format_generated_output_disclosure(generated_output_skipped)
    if _output_disclosure:
        print(_output_disclosure, file=sys.stderr)
    # ADR-0004 point 9: files the VCS ignores and does not track are not
    # part of what is described; name them, so a wrong exclusion is visible.
    vcs_ignored_skipped = vcs_ignored_summary(
        file_index.vcs_ignored_skipped, repo_root,
    )
    _ignored_disclosure = format_vcs_ignored_disclosure(vcs_ignored_skipped)
    if _ignored_disclosure:
        print(_ignored_disclosure, file=sys.stderr)
    # ...and when git could not answer at all, that nothing was left out
    # for that reason: "no answer" is not "nothing is ignored".
    _unanswered_disclosure = format_vcs_unanswered_disclosure(file_index.vcs_unanswered)
    if _unanswered_disclosure:
        print(_unanswered_disclosure, file=sys.stderr)
    # ADR-0004 point 10: and what the repository's own config reclassified as
    # test input. Recorded whenever a .hypergumbo.toml exists (`dirs: []` when
    # it declares none), so a re-reading command knows the declaration.
    from .paths import _path_rule_reason
    declared_test_inputs = (
        declared_summary(_declaration, file_index.all_files(), _path_rule_reason)
        if _has_project_config else None
    )
    _declared_disclosure = format_declared_disclosure(declared_test_inputs)
    if _declared_disclosure:
        print(_declared_disclosure, file=sys.stderr)

    # Detect repo profile (languages, frameworks) with LOC counting.
    # Analyzers will read the same files shortly, so OS cache is warm.
    run_status.phase("Detecting profile")
    profile = detect_profile(repo_root, extra_excludes=extra_excludes, frameworks=frameworks, count_loc=True)
    behavior_map["profile"] = profile.to_dict()

    # Detect internal package roots for supply chain classification
    package_roots = detect_package_roots(repo_root)

    # Set global file size limit so all analyzers using find_files()
    # automatically skip oversized files (e.g., minified JS, huge HTML).
    set_max_file_bytes(max_file_bytes)

    # Run all language analyzers using consolidated registry
    run_status.phase("Running analyzers")
    # What each file's imports bind, filled by the analyzers and read by the
    # linkers (ADR-0064 piece b): the one per-file table that crosses over.
    import_scopes: dict[str, ImportScope] = {}
    # What a semantic backend's index references at each token, filled by
    # that backend and read by the site-resolution linker (scip/sites.py).
    site_references: "SiteTable" = {}
    # Pass profile through so the dispatcher can short-circuit analyzers
    # whose languages have 0 files in this repo (file-presence pre-filter;
    # WI-jadig, INV-manov).
    (
        analysis_runs,
        all_symbols,
        all_edges,
        all_usage_contexts,
        limits,
        captured_symbols,
        dependency_manifest,
    ) = run_all_analyzers(
        repo_root, max_files=max_files, profile=behavior_map["profile"],
        import_scopes=import_scopes, site_references=site_references,
    )
    _log_memory("after analyzers")

    # Resolve deferred symbol references (INV-002)
    # UsageContexts extracted during analysis may have symbol_ref=None when
    # the target symbol is in a different file. Now that we have the complete
    # symbol table, resolve these references using multi-strategy lookup.
    run_status.phase("Resolving symbol references")
    resolution_stats = resolve_deferred_symbol_refs(all_symbols, all_usage_contexts)
    if resolution_stats.total_resolved > 0:
        _log_memory(  # pragma: no cover - debug logging
            f"resolved {resolution_stats.total_resolved}/{resolution_stats.total_unresolved} "
            f"deferred refs (exact={resolution_stats.resolved_exact}, "
            f"suffix={resolution_stats.resolved_suffix})"
        )

    # Strip the machine-specific absolute ``repo_root`` prefix (WI-hopug) from
    # all Symbol IDs, Edge endpoints, and UsageContext fields now that the
    # symbol table is fully resolved. Must run before ranking / entrypoints /
    # handler-slice emission so every downstream consumer observes a single,
    # portable set of identifiers.
    _relativize_ir_paths(repo_root, all_symbols, all_edges, all_usage_contexts)

    # ADR-0057 §3 (WI-kokiz): the merge pass — top of Phase C, after
    # relativization and BEFORE the first consumer that reads kind / meta
    # (refine_frameworks, next). Two producers' records for one declaration
    # (tree-sitter `rust` and the `rust_analyzer` SCIP arm) become one Symbol
    # with a new id; every edge from both is rewired; the pass is a no-op when
    # one producer emitted. It refuses, naming the analyzer, a producer with no
    # merge declaration — that exception is the refusal, not a fallthrough.
    from .analyze.merge_producers import merge_producer_records
    _merge_report = merge_producer_records(
        all_symbols, all_edges, analysis_runs, usage_contexts=all_usage_contexts,
        policy=_arbitration_policy,
    )
    if _merge_report.merged:
        _log_memory(  # pragma: no cover - debug logging
            f"producer merge: {len(_merge_report.merged)} declarations folded "
            f"across {', '.join(_merge_report.languages)}; "
            f"{len(_merge_report.ambiguous)} left ambiguous"
        )

    # Refine framework list using import evidence (post-analysis validation).
    # Frameworks detected from manifests are cross-referenced against actual
    # import edges to distinguish production frameworks from dev/test-only ones.
    if profile.framework_mode == "auto":
        from .profile import refine_frameworks
        profile = refine_frameworks(profile, all_edges, all_symbols)
        behavior_map["profile"] = profile.to_dict()

    # Enrich symbols with framework concept metadata (ADR-3aaa)
    # This applies YAML-based patterns to add concept info (route, model, etc.)
    # to symbols based on their decorators, base classes, annotations, AND
    # usage contexts for call-based frameworks like Django URLs.
    run_status.phase("Enriching symbols")
    detected_frameworks = set(profile.frameworks)
    # Enrichment is a pass like any other, so it is recorded (WI-tivif), with
    # per-YAML counts (zeros included) in metrics.framework_patterns.
    _fp_run = AnalysisRun.create(  # nosec B106 — pass_id is a pass identifier, not a password
        pass_id="framework-patterns", version=PASS_VERSION,
        config_fingerprint=compute_config_fingerprint(
            {"pass_id": "framework-patterns",
             "frameworks": sorted(detected_frameworks)}
        ),
    )
    _fp_clock = PassClock()
    framework_pattern_counts: dict[str, int] = {}
    enrich_symbols(
        all_symbols, detected_frameworks, all_usage_contexts,
        report=framework_pattern_counts, edges=all_edges,
    )
    # An analyzer's route marker is a route only with a web framework of its
    # language declared (convention languages) or imported into its file
    # (route_evidence); the rest go, with their edges, before anything reads
    # them as routes. Declared means in a manifest: a framework the profile
    # moved to dev_frameworks for want of an import is declared still (a
    # Phoenix router's `use AppWeb, :router` imports no Phoenix module).
    from .route_evidence import drop_unevidenced_route_markers
    _unevidenced = drop_unevidenced_route_markers(
        all_symbols, all_edges, all_usage_contexts,
        detected_frameworks | set(profile.dev_frameworks),
    )
    if _unevidenced:
        all_symbols[:] = [s for s in all_symbols if s.id not in _unevidenced]
        all_edges[:] = [
            e for e in all_edges
            if e.src not in _unevidenced and e.dst not in _unevidenced
        ]
    _fp_clock.read().stamp(_fp_run)
    _fp_matched = [n for n in framework_pattern_counts.values() if n]
    _fp_run.silence_reason = "" if _fp_matched else silence_reason_for_candidates(_fp_matched)
    analysis_runs.append(_fp_run.to_dict())

    # Materialize route symbols from enriched concept metadata (WI-lodik).
    # Annotation-based frameworks (JAX-RS, Spring MVC, ASP.NET) tag handler
    # methods with concept=route but don't create route-marker IR nodes.
    # This step creates those nodes so the route_handler linker can produce
    # dispatches_to edges.
    from .framework_patterns import (
        expand_class_based_view_routes,
        materialize_route_symbols,
    )
    # Mint a real AnalysisRun for each route-materialization post-pass (WI-tufil)
    # so the route-marker symbols they emit carry a non-empty origin_run_id
    # joining a run in this artifact's analysis_runs (WI-mosil), mirroring the
    # boundary-synthesis pass below. The pass_ids are registered in
    # catalog._BUILTIN_PIPELINE_PASS_IDS / pass_metadata.GAP_PASSES.
    _route_mat_run = AnalysisRun.create(  # nosec B106 — pass_id is a pass identifier, not a password
        pass_id="route-materializer", version=PASS_VERSION,
        config_fingerprint=compute_config_fingerprint(
            {"pass_id": "route-materializer"}
        ),
    )
    # Each of these two serial post-passes carries its measured wall time and
    # its own-thread CPU time (pass_clock), not just the 1 ms duration floor
    # (INV-gizik; WI-nuvam).
    _route_mat_clock = PassClock()
    materialized_routes = materialize_route_symbols(
        all_symbols, origin_run_id=_route_mat_run.execution_id
    )
    if materialized_routes:
        all_symbols.extend(materialized_routes)
    # Recorded whether or not it emitted; a run that is absent cannot say it
    # found nothing (WI-tivif). Candidates: the symbols carrying a route
    # concept, the construct this pass materializes.
    _record_post_pass(
        analysis_runs, _route_mat_run, _route_mat_clock, len(materialized_routes),
        [s for s in all_symbols if _has_route_concept(s)],
    )

    # Expand Django CBV routes (WI-lojoh; single ANY route per as_view()
    # registration) into one route per declared HTTP method on the view
    # class. Runs after materialize_route_symbols so any newly minted route
    # symbols can also be expanded.
    _cbv_run = AnalysisRun.create(  # nosec B106 — pass_id is a pass identifier, not a password
        pass_id="django-cbv-method-expander", version=PASS_VERSION,
        config_fingerprint=compute_config_fingerprint(
            {"pass_id": "django-cbv-method-expander"}
        ),
    )
    _cbv_clock = PassClock()
    cbv_expanded, cbv_removed_ids = expand_class_based_view_routes(
        all_symbols, origin_run_id=_cbv_run.execution_id
    )
    if cbv_removed_ids:
        all_symbols = [s for s in all_symbols if s.id not in cbv_removed_ids]
    if cbv_expanded:
        all_symbols.extend(cbv_expanded)
    # Candidates: class-based-view routes, what this pass expands (WI-tivif).
    _record_post_pass(
        analysis_runs, _cbv_run, _cbv_clock, len(cbv_expanded),
        [s for s in all_symbols if (s.meta or {}).get("is_class_based_view")],
    )

    # Run cross-language linkers
    run_status.phase("Running linkers")
    #
    # Every linker is registered via the @register_linker decorator in
    # linkers/registry.py (like analyzers) and runs through run_all_linkers;
    # there are no explicit per-linker calls here.
    # This enables new linkers to be added without modifying this file.
    # LinkerContext provides all inputs; each linker picks what it needs.
    linker_ctx = LinkerContext(
        repo_root=repo_root,
        symbols=all_symbols,
        edges=all_edges,
        captured_symbols=captured_symbols,
        import_scopes=import_scopes,
        site_references=site_references,
        detected_frameworks=set(profile.frameworks),
        detected_languages=set(profile.languages.keys()),
    )
    for _linker_name, linker_result in run_all_linkers(linker_ctx, limits=limits):
        if linker_result.run is not None:
            analysis_runs.append(linker_result.run.to_dict())
        all_symbols.extend(linker_result.symbols)
        all_edges.extend(linker_result.edges)
    # Linkers mint ids from absolute paths too (openapi: the spec's path):
    # made relative here, before anything (a fingerprint, an edge key) is
    # derived from them.
    _relativize_ir_paths(repo_root, all_symbols, all_edges, all_usage_contexts)

    # Normalize linker-produced symbol/usage-context paths (same as analyzers
    # in run_all_analyzers). The call above has stripped the root as
    # ``str(repo_root)``; what is left to strip here is the root spelled with
    # forward slashes where ``str(repo_root)`` holds backslashes.
    from .paths import normalize_path as _norm_path

    _root_prefix = _norm_path(str(repo_root)).rstrip("/") + "/"
    for sym in all_symbols:
        normed = _norm_path(sym.path)
        if normed.startswith(_root_prefix):
            sym.path = normed[len(_root_prefix):]  # pragma: no cover
    for uc in all_usage_contexts:
        normed = _norm_path(uc.path)
        if normed.startswith(_root_prefix):
            uc.path = normed[len(_root_prefix):]  # pragma: no cover

    # One file pseudo-symbol per path (INV-movor): two producers' file nodes
    # for one path (a component's `typescript:` beside its `vue:`) become the
    # one in the file's own language, every edge rewired. After the linkers,
    # which can mint a file node too, and before deduplicate_edges below,
    # which folds the edges the rewiring made identical.
    from .analyze.file_records import (
        name_file_pseudo_symbols_by_path,
        unify_file_pseudo_symbols,
    )
    unify_file_pseudo_symbols(all_symbols, all_edges, all_usage_contexts)
    # Each file node is named by its path, whichever producer kept it.
    name_file_pseudo_symbols_by_path(all_symbols)

    # synthetic:F2 (5a): backstop stable_id / display_label / fingerprint on
    # Class-B synthetic protocol-synth Symbols the linkers left null (post-pass,
    # AFTER linkers extend all_symbols and paths are normalized, BEFORE
    # fingerprint stamping so that pass skips the now-stamped Class-B nodes).
    # Identity-neutral (per-field skip-if-set); the producer half of META-huvuh.
    populate_synthetic_class_b_identity(all_symbols)

    # ADR-0035 §3 identity reconciliation (the producer half of INV-tazaj).
    # Runs AFTER the enclosure post-pass (so per-site `uses` edges exist to
    # rewire onto LOGICAL hubs) and BEFORE finalize (R1: set membership is final
    # on finalize entry) and the deduplicate_edges call below (which collapses
    # the now-identical rewired edges). Order matters: dedup the LOGICAL families
    # to one hub node FIRST, then occurrence-index the remaining within-file SITE
    # collisions so each distinct site gets a distinct stable_id.
    dedup_logical_synthetic_identities(all_symbols, all_edges)
    # Widen LOGICAL route ids with the (now repo-relative) declaring file +
    # language so cross-file / cross-language same-(method,path) routes do not
    # collide (WI-gokiv). Runs BEFORE the within-file split
    # so two same-route declarations in one file get the :occ: ordinal afterwards.
    widen_route_stable_ids(all_symbols)
    split_within_file_stable_id_collisions(all_symbols)

    # Deduplicate edges by edge_key (src + dst + type, ignoring line) and
    # remove self-loops (src == dst) which inflate centrality without adding
    # useful connectivity. Common sources: visitor patterns, name collisions.
    # Using edge_key instead of edge.id catches duplicate relationships at
    # different call sites (e.g. many calls from one method to the same
    # callee).
    all_edges = deduplicate_edges(all_edges, remove_self_loops=True)
    # The partial-install check below reads linker_ctx after classification;
    # point it at the deduplicated list so the pre-dedup one can be freed.
    linker_ctx.edges = all_edges
    _log_memory("after linkers")

    # Stamp structural fingerprints (WI-fanun) on analyzer-produced source
    # Symbols; a non-canonical producer value on a node with a language is
    # replaced. Centralised in
    # hypergumbo_core.fingerprint so no analyzer change is required.
    run_status.phase("Stamping fingerprints")
    from .fingerprint import stamp_symbol_fingerprints
    stamp_symbol_fingerprints(all_symbols, repo_root)

    # Apply supply chain classification to all symbols
    run_status.phase("Classifying symbols")
    _classify_symbols(all_symbols, repo_root, package_roots, limits=limits)

    # Check for partial installation issues (ADR-0010 Item 8). Emit warnings
    # for: unanalyzed files, partial linker requirements, the rust-analyzer
    # backend disclosure. It runs after
    # classification because the linker-requirement counts include only
    # first-party code (tiers 1-2, ADR-0004 point 3a): linker_ctx.symbols is
    # all_symbols, so the tiers stamped above are visible to it.
    check_partial_install_warnings(
        profile, linker_ctx, emit_warnings=True, repo_root=repo_root,
    )

    del linker_ctx, captured_symbols, import_scopes, site_references  # Free linker data structures

    # Now that Symbol.is_test_file is set, strip naming-convention framework
    # concepts (service_by_name / controller_by_name / handler_by_name) from
    # test-file symbols (WI-bosab). enrich_symbols runs earlier (before
    # linkers, so it cannot see the canonical is_test_file verdict), so a test
    # fixture like `class MyService` in tests/ is labelled a production
    # service until here.
    strip_test_file_only_concepts(all_symbols)

    # Tier filter: route promotion, the DERIVED (tier 4) drop with every edge
    # touching a dropped node (INV-saruf), and the limits record (WI-tulit).
    # ONE function, shared with the per-PR claims-coverage guard so the
    # guard's population is this pipeline's (INV-hotib / WI-jizam); the
    # body is in tier_filter.py.
    all_symbols, all_edges = apply_tier_filter(
        all_symbols, all_edges, max_tier, limits,
    )

    # Exclude non-code node kinds by default.  Documentation/config nodes
    # (markdown sections, TOML tables, INI settings), CSS structural nodes
    # (selectors, rule sets, media queries), bodyless property declarations
    # (.properties keys, QML, objective-c @property), and config-metadata nodes
    # (.gitignore patterns, npm scripts) are typically degree-0 and add
    # noise without architectural insight.
    if not include_docs:
        # Default view drops degree-0 noise (docs/config/CSS section+table
        # nodes, bare npm run-scripts) so the map carries architectural signal.
        # The predicate — including the WI-papag entry_role=script split that
        # keeps entrypoint-bearing pyproject/console-scripts (ADR-0043 §5 C3)
        # while filtering npm run-scripts (audit-findings 0005) — lives in
        # noise_filter.is_noise_symbol.
        noise_ids = {s.id for s in all_symbols if is_noise_symbol(s)}
        all_symbols = [s for s in all_symbols if not is_noise_symbol(s)]
        all_edges = [
            e for e in all_edges
            if e.src not in noise_ids and e.dst not in noise_ids
        ]

    # Create boundary nodes for dangling edge endpoints (WI-sikur / INV-miniz).
    # Edges to external functions (stdlib, npm packages, etc.) would otherwise
    # break slice traversal by pointing to nonexistent nodes.
    # The synthesizer collapses dangling refs by (lang, name, kind) and
    # returns an id_remap so we can rewrite edges to point at the canonical
    # boundary Symbols (WI-fozoh). Without this rewrite, edges would still
    # reference the original (now-absent) per-reference dangling ids.
    # Boundary synthesis is a real AnalysisRun whose execution_id is stamped
    # into the boundary nodes' origin_run_id (synthetic:F1, WI-sijut/WI-mosil).
    # This block runs HERE, AFTER tier+noise filtering (Phase D), so the
    # node/edge set it sees is final — finalize's (run-lifecycle:F1) R1 entry
    # precondition (WI-pozur, ADR-0043 §4, C2 — Phase E). The tier filter
    # removes a removed node's edges with it (INV-saruf), so nothing here is
    # minted for a filtered in-tree source; what remains dangling are
    # endpoints that never had a node.
    _boundary_run = AnalysisRun.create(  # nosec B106 — pass_id is a pass identifier, not a password (bandit B106 false-positives on any "pass*" funcarg)
        pass_id="boundary_external_symbol_synthesis", version=PASS_VERSION,
        config_fingerprint=compute_config_fingerprint(
            {"pass_id": "boundary_external_symbol_synthesis"}
        ),
    )
    _boundary_clock = PassClock()
    # The construct this pass resolves is a dangling edge endpoint (WI-tivif).
    _known_ids = {s.id for s in all_symbols}
    _dangling = [
        e for e in all_edges if e.src not in _known_ids or e.dst not in _known_ids
    ]
    boundary, id_remap = create_boundary_nodes(
        all_symbols, all_edges, dependency_manifest=dependency_manifest,
        origin_run_id=_boundary_run.execution_id,
        ecosystem_classifier=_make_ecosystem_classifier(),
    )
    if boundary:
        all_symbols.extend(boundary)
    # Stamp this synthesis pass's duration + node count (INV-gizik; it emits
    # external_symbol placeholder Symbols; edge changes are remaps, not new
    # edges, so edges_emitted stays 0), plus its own CPU time (WI-nuvam).
    # Recorded whether or not it created a node (WI-tivif).
    _record_post_pass(
        analysis_runs, _boundary_run, _boundary_clock, len(boundary), _dangling,
    )
    if id_remap:
        all_edges = apply_external_id_remap(all_edges, id_remap)
    _log_memory("after boundary nodes")

    # Rank symbols by importance (centrality + tier weighting) for output ordering
    run_status.phase("Ranking symbols")
    ranked = rank_symbols(
        all_symbols, all_edges,
        first_party_priority=True,
        min_edge_confidence=0.5,
    )
    ranked_symbols = [r.symbol for r in ranked]
    del ranked  # Free RankedSymbol wrappers

    # Boundary nodes (synthetic Symbols for unresolved external edge endpoints
    # created by ir.create_boundary_nodes per WI-sikur / INV-miniz) are kept
    # in the output. Display surfaces (sketch / compact / search) filter
    # them via ir.is_external_boundary so the
    # presentation stays focused on first-party code, but the JSON exposes
    # them so disk-load consumers (slice / verify-claims / test-coverage)
    # can resolve every edge endpoint to a node and reason over the
    # boundary's supply_chain.tier (e.g., tier-3 wrappers that may reach
    # the network).

    # ADR-0043 §6/§6.1: the single finalize() reconcile point. The node/edge set is final
    # here (Phase D filtering + Phase E boundary synthesis + ranking are done — finalize's R1
    # entry precondition). finalize() runs the finalizers in one ordered pass:
    # re-relativize backstop, pass_version backfill (WI-mipul), run_signature
    # recompute (META-hufaz), repo_fingerprint stamp (INV-tofur), skipped→limits, sub-steps
    # 6c-7e (magnet demotion, edge resolution, stub demotion, visibility, repro grammars,
    # owner ancestors, reproducible runs), commit-dicts,
    # and the validate_ir call (structurally last). Budget/compact projections still run
    # after it returns; the tiered projection re-derives its nodes_summary from the FINAL
    # post-shrink arrays via compact.recompute_view_summary (projection:F1 / INV-pazur).
    _fin_ctx = FinalizeContext(
        arbitration_policy=_arbitration_policy,
        symbols=ranked_symbols,
        edges=all_edges,
        usage_contexts=all_usage_contexts,
        analysis_runs=analysis_runs,
        behavior_map=behavior_map,
        limits=limits,
        repo_root=repo_root,
        pass_metadata=build_pass_metadata(),
        reproducible=reproducible,
    )
    finalize(_fin_ctx)
    all_nodes = behavior_map["nodes"]
    all_edge_dicts = behavior_map["edges"]
    # Free the UsageContext objects before the expensive downstream passes (metrics,
    # entrypoints, handler-slices, sketch, projections): finalize already serialized them
    # into behavior_map["usage_contexts"], so drop both the local name AND the carrier's
    # reference (otherwise _fin_ctx would pin them until the end of the function).
    _fin_ctx.usage_contexts = []
    del all_usage_contexts

    # Compute metrics from analyzed nodes and edges
    run_status.phase("Computing metrics")
    behavior_map["metrics"] = compute_metrics(
        all_nodes, all_edge_dicts, profile=behavior_map.get("profile"),
        framework_patterns=framework_pattern_counts,
    )

    # Detect and store entrypoints (computed from symbols, persisted for convenience)
    run_status.phase("Detecting entrypoints")
    candidates = detect_entrypoint_candidates(all_symbols, all_edges, repo_root=repo_root)
    behavior_map["entrypoints"] = [
        ep.to_dict()
        for ep in apply_rank_floor_and_cap(candidates, all_symbols)
    ]
    # Every request handler BEFORE the rank floor and the size cap that
    # ``entrypoints`` applies (WI-vumig). ``entrypoints`` is a ranked
    # overview; verify-claims' unseeded-ingress disclosure is a completeness
    # statement and reads this list.
    behavior_map["request_ingress"] = request_ingress_entries(candidates)
    del candidates  # Free Entrypoint objects

    # Emit per-handler forward slices (WI-sihok) alongside the main output so
    # "what does this handler touch?" is answerable without a follow-up
    # `hypergumbo slice --entry <handler>` invocation. Uses behavior_map's
    # in-memory node/edge dicts (already ranked) for inlined slice payloads.
    #
    # Write the fan-out into ``<stem>.slices/`` next to the ``--out`` target
    # rather than spreading ``slice.handler.*.json`` files alongside the main
    # result (WI-rimos). A stem-derived subdirectory keeps the user's --out
    # directory tidy and keeps successive runs with different --out values
    # (e.g. ``--out /tmp/round-01.json`` then ``--out /tmp/round-02.json``)
    # from sharing a slice namespace and clobbering each other's slices.
    slice_dir = out_path.parent / f"{out_path.stem}.slices"
    handler_slice_files = _emit_handler_slices(
        behavior_map,
        all_symbols,
        all_edges,
        repo_root,
        slice_dir,
        max_handler_slices=max_handler_slices,
        enabled=enable_handler_slices,
    )
    generated_files.extend(handler_slice_files)

    # Compute supply chain summary. Discovery gitignore-excludes derived dirs
    # (dist/build/__pycache__/...) before the tier-4 classifier sees them, so
    # we recover them with a direct scan (WI-jafoz) to keep derived_skipped
    # an honest "what did we ignore" view rather than a silent {files:0}.
    behavior_map["supply_chain_summary"] = _compute_supply_chain_summary(
        all_symbols, derived_paths=_find_derived_skipped(repo_root),
        installed_deps_skipped=installed_deps_skipped,
        generated_output_skipped=generated_output_skipped,
        vcs_ignored_skipped=vcs_ignored_skipped,
        declared_test_inputs=declared_test_inputs,
    )
    _vendored_disclosure = format_vendored_disclosure(
        behavior_map["supply_chain_summary"]["vendored_analysed"],
    )
    if _vendored_disclosure:
        print(_vendored_disclosure, file=sys.stderr)

    # Pre-extract sketch data (config, readme)
    # This avoids needing to load the embedding model later in sketch mode
    from .sketch import (
        _extract_config_info, _extract_readme_description,
        ConfigExtractionMode,
    )
    # Pre-extract sketch data (config, readme) if requested
    # This avoids reloading the embedding model when generating sketches later
    if include_sketch_precomputed:
        run_status.phase("Pre-computing sketch data: config")
        sketch_precomputed: dict[str, str | list[str] | None] = {}
        # Agent instruction files are never quoted (sketch._held_back): found
        # once here for the configuration. The README description is kept
        # even for an imported README, by owner decision.
        from .agent_instructions import find_instruction_files

        held_back = frozenset(find_instruction_files(repo_root))

        # Extract config info using HYBRID mode (best quality, uses embeddings)
        try:
            sketch_precomputed["config_info"] = _extract_config_info(
                repo_root, mode=ConfigExtractionMode.HYBRID, held_back=held_back,
            )
        except Exception:  # pragma: no cover - graceful degradation
            sketch_precomputed["config_info"] = ""

        # Extract README description (uses embedding model)
        run_status.phase("Pre-computing sketch data: README")
        try:
            sketch_precomputed["readme_description"] = _extract_readme_description(repo_root)
        except Exception:  # pragma: no cover - graceful degradation
            sketch_precomputed["readme_description"] = None

        # Pre-compute the Additional-Files ranking scores
        # (`additional_file_centrality_scores`): the symbol-mention DENSITY of
        # the NON-SOURCE config/doc files surfaced in the sketch's Additional
        # Files section — Σ in-degree of mentioned symbols ÷ file length, an
        # unbounded relative ranking key, NOT a [0,1] centrality (WI-sigof; see
        # CentralityResult). Pre-computing here avoids expensive ripgrep/regex
        # work during sketch generation.
        #
        # file-anchor:F4 — `content_source_paths` excludes file-kind anchors
        # (only CONTENT nodes count as "source"), so the file-anchor:F1 candidate
        # anchors (minted for these same files at the orchestrator chokepoint)
        # are NOT re-subtracted from the candidate set. That keeps the surface
        # populated AND makes every centrality key a real node path (the WI-rajod
        # subset invariant; `additional_file_candidates` is the shared selector
        # both sites use).
        from .discovery import DEFAULT_EXCLUDES
        from .sketch import ADDITIONAL_FILES_EXCLUDES
        from .taxonomy import additional_file_candidates

        content_source_paths: set[str] = {
            sym.path for sym in all_symbols if sym.path and sym.kind != "file"
        }
        if file_index is not None:
            _all_repo_files = file_index.all_files()
        else:  # pragma: no cover - file_index always set in run_survey
            _all_repo_files = [f for f in repo_root.rglob("*") if f.is_file()]
        candidate_files = additional_file_candidates(
            repo_root, _all_repo_files, content_source_paths,
            list(DEFAULT_EXCLUDES) + ADDITIONAL_FILES_EXCLUDES,
        )

        # Compute centrality scores for all candidates
        run_status.phase("Pre-computing sketch data: file mentions")
        if candidate_files and all_symbols:
            raw_in_degree = compute_raw_in_degree(all_symbols, all_edges)
            centrality_result = compute_symbol_mention_centrality_batch(
                files=candidate_files,
                symbols=all_symbols,
                in_degree=raw_in_degree,
                min_in_degree=2,
                max_file_size=100 * 1024,
            )
            # Store as relative path strings for JSON serialization
            sketch_precomputed["additional_file_centrality_scores"] = {
                str(f.relative_to(repo_root)): score
                for f, score in centrality_result.normalized_scores.items()
            }
        else:  # pragma: no cover - defensive: no candidates or no symbols
            sketch_precomputed["additional_file_centrality_scores"] = {}

        behavior_map["sketch_precomputed"] = sketch_precomputed

    # (The skipped→limits drain and the behavior_map["limits"] commit are finalize() sub-step 6.)

    # Ensure parent directory exists (even if caller gives nested paths later)
    user_out_mkdir(out_path.parent, parents=True, exist_ok=True)

    # `--no-sketch-fan-out` is an explicit named flag (WI-kojob) that
    # collapses to the same effect as `budgets=none`. The named form
    # is more discoverable in --help and reads cleanly in scripts; it
    # wins over any explicit `budgets=...` value because the user's
    # intent ("don't fan out") is more specific than the budgets
    # detail.
    if no_sketch_fan_out:
        budgets = "none"

    # Generate budget-tiered output files BEFORE compact mode
    # (budget files are always based on full analysis, not compact)
    if budgets != "none":
        budget_specs: list[str]
        if budgets is None or budgets == "default":
            budget_specs = list(DEFAULT_TIERS)
        else:
            budget_specs = [b.strip() for b in budgets.split(",") if b.strip()]

        # When gzipping (WI-kojob), the user's out_path ends in `.gz`
        # (e.g. `output.json.gz`). `generate_tier_filename` splits on
        # the last extension, which would produce `output.json.4k.gz`
        # instead of the natural `output.4k.json.gz`. Compute the
        # budget filename from the un-suffixed stem, then re-append
        # `.gz` so the on-disk layout reads as
        # `<stem>.<tier>.json.gz`.
        if gzip_output and str(out_path).endswith(".gz"):
            budget_base = str(out_path)[: -len(".gz")]
        else:
            budget_base = str(out_path)

        # Generate each budget file from full behavior map. The tiers share
        # what they derive from the symbols and edges alone.
        from .compact import TierInputs
        tier_inputs = TierInputs(all_symbols, all_edges)
        for budget_spec in budget_specs:
            try:
                target_tokens = parse_tier_spec(budget_spec)
                budget_path = Path(generate_tier_filename(budget_base, budget_spec))
                if gzip_output:
                    budget_path = Path(str(budget_path) + ".gz")
                tiered_map = format_tiered_behavior_map(
                    behavior_map, all_symbols, all_edges, target_tokens,
                    inputs=tier_inputs,
                )
                if tiered_map["tier_tokens_used"] > target_tokens:
                    # One node is left and the file is still over: what does
                    # not depend on the node selection exceeds the budget by
                    # itself. The file says so (``tier_tokens_used``); say it
                    # here too, where the person who asked for the tier is.
                    print(
                        f"[warn] {budget_path.name} is "
                        f"{tiered_map['tier_tokens_used']} tokens, over its "
                        f"{target_tokens}-token budget with one node kept: "
                        "the sections that do not depend on the node "
                        "selection are larger than the budget",
                        file=sys.stderr,
                    )
                # Gzip budget tiers when the main output is gzipped
                # (WI-kojob). Keeps the on-disk layout consistent: all
                # artifacts produced by one invocation share the same
                # compression mode.
                if gzip_output:
                    from .safety_zones import user_out_open_json_dump_gzip
                    user_out_open_json_dump_gzip(
                        budget_path, tiered_map, reproducible=reproducible,
                    )
                else:
                    user_out_open_json_dump(budget_path, tiered_map)
                generated_files.append(budget_path)
                # Free memory between tiers (for very large repositories)
                del tiered_map
                _collect_if_large(len(all_symbols) + len(all_edges))
            except ValueError:
                # Skip invalid tier specs silently
                pass
        # The shared inputs hold the symbols and edges and their
        # centralities; let them go with the tiers.
        del tier_inputs

    # Apply compact mode if requested (modifies main output only)
    if compact:
        # One global ranking, not per-language floors (WI-kolal, D12; see
        # cmd_compact).
        config = CompactConfig(
            target_coverage=coverage, language_proportional=False
        )
        behavior_map = format_compact_behavior_map(
            behavior_map, all_symbols, all_edges, config,
            connectivity_aware=connectivity,
        )

    # ADR-0033/ADR-0043 §6: validate_ir + the validation_report run inside finalize()
    # (sub-step 10, structurally last over the final substrate). Only the stderr warning
    # summary is emitted here (I/O). In compact mode behavior_map was rebound above;
    # format_compact_behavior_map preserves finalize's validation_report (and analysis_runs)
    # through the projection — it strips only the heavy usage_contexts / sketch_precomputed
    # / request_ingress blocks (WI-judun), so the quality signal survives compact. The shrink-only ratchet gate
    # is packages/hypergumbo-core/tests/test_validation_report_empty.py.
    from .spec_validator import emit_stderr_summary
    emit_stderr_summary(_fin_ctx.violations)

    # The CONSUMER half of the pass-silence axis (INV-bikaj, INV-nanon).
    # Stamping silence_reason makes the reason recordable; this line makes it
    # OBSERVED. Emitted next to
    # the validator summary and under the same discipline -- one line, stderr,
    # and silent when every pass produced output.
    from .pass_silence import emit_silence_summary
    emit_silence_summary(behavior_map.get("analysis_runs", []))

    # The OTHER half of the same question (WI-dukoh, ADR-0056 W2). The line
    # above answers "this pass ran and emitted nothing -- why?"; this one
    # answers "this pass did not run at all -- why?". They are separate lines
    # because they are separate populations with separate denominators, and
    # merging them would make a pass that never ran look like a pass that
    # found nothing -- the absent-versus-empty substitution one level up.
    from .pass_silence import emit_skip_summary
    emit_skip_summary(
        (behavior_map.get("limits") or {}).get("skipped_passes", []),
        ran=len(behavior_map.get("analysis_runs", [])),
    )

    # The files no pass could finish (an exception while reading one file
    # skips that file, not the pass): the same honesty, one level down.
    from .analyze.base import failed_file_summary
    _failed_line = failed_file_summary(
        (behavior_map.get("limits") or {}).get("failed_files", []),
    )
    if _failed_line is not None:
        sys.stderr.write(_failed_line + "\n")

    # The THIRD outcome (WI-mamiv, WI-didag). The two lines above report two
    # populations; the WI-didil contract says every registered analyzer lands
    # in one of them. It can land in neither — a producer that emits output
    # without an AnalysisRun is drained and then dropped from the accounting,
    # putting nodes and edges into the artifact from a pass visible nowhere
    # in the catalog. This line reports that.
    from .analyze.registry import get_all_analyzers
    from .pass_silence import census_silence, emit_unaccounted_warning
    emit_unaccounted_warning(census_silence(
        behavior_map.get("analysis_runs", []),
        (behavior_map.get("limits") or {}).get("skipped_passes", []),
        catalog_pass_ids=[a.name for a in get_all_analyzers()],
    ))

    # A production reader for the pass dependency declarations (the
    # depends_on conjuncts; WI-jijor, ADR-0056 W1), used as a falsification
    # detector rather than a gate: it reports a pass that EMITTED OUTPUT
    # while one of its declared prerequisites was not in the active set,
    # which proves the DECLARATION wrong. Advisory only; it never raises and
    # never suppresses a pass, so unlike a gate (INV-hujog) it cannot lose
    # an edge. Wired here (not at catalog-build time)
    # because it needs the runs.
    from .catalog import emit_falsified_dependency_summary, get_default_catalog
    emit_falsified_dependency_summary(
        get_default_catalog().passes, behavior_map.get("analysis_runs", []),
    )

    # Drop this function's references: behavior_map["nodes"] / ["edges"] hold the
    # Symbols and Edges themselves (record_dicts.RecordDicts), and the writer makes
    # each one's dict as it writes it. The collection after the deletions is for
    # cycles, and is forced on a very large graph only (_collect_if_large).
    _graph_size = len(all_symbols) + len(all_edges)
    del all_symbols
    del all_edges
    del ranked_symbols
    del _fin_ctx  # holds refs to symbols/edges/usage_contexts via the carrier
    _collect_if_large(_graph_size)
    _log_memory("after cleanup")

    run_status.phase("Writing output")
    if gzip_output:
        from .safety_zones import user_out_open_json_dump_gzip
        user_out_open_json_dump_gzip(
            out_path, behavior_map, reproducible=reproducible,
        )
    else:
        user_out_open_json_dump(out_path, behavior_map)
    generated_files.append(out_path)
    _log_memory("after write")

    # The global file index is released by ``_releases_file_index`` on every
    # exit path of this function, including the merge pass's refusal.
    return generated_files


# ADR-0042 (WI-kisoj): ``run_behavior_map`` is a deprecated alias for
# ``run_survey`` (the "survey" concept rename). Kept for the one-minor-version
# window so existing call-sites resolve without a mass rename; removed at
# window-close. Assignment (not a wrapper) so the
# signature and introspection stay identical.
run_behavior_map = run_survey


def print_all_help(parser: argparse.ArgumentParser) -> None:
    """Print help for main parser and all subcommands."""
    # Print main help
    parser.print_help()
    print("\n" + "=" * 78)
    print("DETAILED SUBCOMMAND HELP")
    print("=" * 78)

    # Get subparsers
    # pylint: disable=protected-access
    subparsers_action = None
    subparsers_group = parser._subparsers
    if subparsers_group is None:  # pragma: no cover - the top parser always has subparsers
        return
    for action in subparsers_group._actions:
        if isinstance(action, argparse._SubParsersAction):
            subparsers_action = action
            break

    if subparsers_action is None:
        return  # pragma: no cover

    group_labels = HELP_GROUP_LABELS

    # Print help for each subcommand, ordered by group
    for name, subparser, group, is_new_group in _get_subparsers_by_group(
        subparsers_action
    ):
        # Print group header when entering a new group
        if is_new_group:
            label = group_labels[group]
            print(f"\n{'=' * 78}")
            print(f"  {label}")
            print("=" * 78)

        print(f"\n{'─' * 78}")
        print(f"  hypergumbo {name}")
        print("─" * 78)
        subparser.print_help()


class _HypergumboParser(argparse.ArgumentParser):
    """An ArgumentParser whose help and usage writes let a broken pipe out.

    argparse writes help, usage and errors through ``_print_message``, which
    on Python 3.11+ swallows any ``OSError`` from the write. A text that
    fits the stream's buffer is still answered: the write lands in the
    buffer and ``main``'s flush meets the dead pipe. A text larger than the
    buffer (``hypergumbo --help`` past 8 KiB, every long subcommand help) is
    written through at once, the ``BrokenPipeError`` is swallowed, the
    buffer is left empty, and the run exited 0 into a pipe nobody read.
    Letting ``BrokenPipeError`` out sends every size to ``main``'s
    broken-pipe arm, as Python 3.10's argparse already did; any other write
    error is still swallowed as argparse intends. Subcommand parsers are
    built from the parent's class, so one override covers the whole CLI.
    """

    def _print_message(self, message: str, file: Any = None) -> None:
        if not message:
            return
        try:
            (file or sys.stderr).write(message)
        except BrokenPipeError:
            raise
        except (AttributeError, OSError):
            pass


def _environment_message(exc: BaseException) -> "str | None":
    """The message for an ``OSError`` that is a condition of the machine
    (:data:`_ENVIRONMENT_CONDITIONS`), or None for anything else.

    Two lines: the condition by name and number, with the path when the
    error carries one (shown through ``visible``: a path is the user's or
    the repository's text), and a line saying it is not a bug.
    """
    if not isinstance(exc, OSError) or exc.errno not in _ENVIRONMENT_CONDITIONS:
        return None
    from .terminal_text import visible

    where = f": {visible(str(exc.filename))}" if exc.filename is not None else ""
    return (
        f"hypergumbo: {_ENVIRONMENT_CONDITIONS[exc.errno]} "
        f"({errno.errorcode[exc.errno]}){where}\n"
        "This is a condition of the machine, not a bug in hypergumbo: put it right and run again."
    )


def _say_on_stderr(message: str) -> None:
    """Print ``message`` on stderr; a stderr that cannot take it is not a
    second failure."""
    try:
        print(message, file=sys.stderr)
    except OSError:  # pragma: no cover - a dead stderr has no reader to tell
        pass


def _silence_broken_std_streams() -> int:
    """Flush stdout and stderr; point each one that cannot be written at
    /dev/null. Returns the exit code the failure calls for, or 0.

    ``EXIT_BROKEN_PIPE`` when either flush failed with ``BrokenPipeError``;
    else ``EXIT_ENVIRONMENT`` when one failed with a condition of the machine
    (``hypergumbo sketch . > /dev/full``: the device is full, and the flush
    is where a buffered stream finds out), said once on stderr when it is
    stdout that failed; else 0.

    WHY BOTH STREAMS. A write that fails with EPIPE leaves its text in the
    stream's buffer, so every later flush fails too -- including the one
    Python makes at interpreter shutdown, and an interpreter whose final
    flush fails exits 120 whatever ``main`` returned. Pointing only stdout
    at /dev/null is not enough: under ``sketch ... 2>&1 | head`` or
    ``... 2>&1 >/dev/null | head`` the line that hits the dead pipe can be
    one of stderr's, and the run still exits 120 (history: WI-lubig).
    Redirecting the fd lets the pending text drain into /dev/null, so the
    shutdown flush is quiet.

    A healthy stream is only flushed, never redirected: its pending output
    reaches its reader. A stream that fails for another reason (closed:
    ``ValueError``; any other ``OSError``) is left alone.
    """
    code = 0
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except BrokenPipeError:
            code = EXIT_BROKEN_PIPE
            _point_stream_at_devnull(stream)
        except OSError as exc:
            message = _environment_message(exc)
            if message is not None:
                _point_stream_at_devnull(stream)
                code = code or EXIT_ENVIRONMENT
                if stream is sys.stdout:
                    _say_on_stderr(message)
        except ValueError:
            pass
    return code


def _point_stream_at_devnull(stream: Any) -> None:
    """``dup2`` /dev/null over ``stream``'s fd. Best-effort: an fd that is
    already unusable has nothing left to quiet."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, stream.fileno())
    except (OSError, ValueError):  # pragma: no cover - fd already unusable
        pass


#: ``main``'s exit codes of its own, set once for every command
#: (history: WI-nidun). A command answers with 0..4 --
#: verify-claims' 1 is ``violated``, and ``add-extras --check`` uses 1 as
#: an answer too -- so a crash or a reader leaving the pipe must not share a
#: code with any of them. 70 is ``EX_SOFTWARE`` from BSD ``sysexits.h``
#: ("internal software error"); 141 is 128 + SIGPIPE, the status a shell
#: reports for a process the signal killed, so ``cmd | head`` reads the same
#: whether Python caught the ``BrokenPipeError`` or the signal did.
EXIT_INTERNAL_ERROR = 70
EXIT_BROKEN_PIPE = 141
#: A condition of the machine stopped the run (sysexits' EX_IOERR): the disk
#: is full, a quota is exceeded, the file system is read-only, a permission
#: is refused. Not a bug, so not 70, and no code a command answers with.
EXIT_ENVIRONMENT = 74
#: Ctrl-C: the status a shell reports for a program SIGINT ended.
EXIT_INTERRUPTED = 130

#: ``OSError`` numbers that are the machine's condition, with the words the
#: message uses. Any other number stays an internal error: a file hypergumbo
#: itself expected and did not find is a bug until shown otherwise.
_ENVIRONMENT_CONDITIONS: Dict[int, str] = {
    errno.ENOSPC: "the disk is full",
    errno.EDQUOT: "the disk quota is exceeded",
    errno.EROFS: "the file system is read-only",
    errno.EACCES: "permission denied",
    errno.EPERM: "the operation is not permitted",
}
#: The run stopped because memory ran out: the guard between an analyzer's
#: files found less headroom than ``HYPERGUMBO_MIN_MEMORY_MB``
#: (``MemoryPressureError``), or an allocation failed (``MemoryError``). 75 is
#: ``EX_TEMPFAIL`` from ``sysexits.h`` ("temporary failure, retry later"): the
#: same command can succeed with more memory, and it is neither bad input (2)
#: nor a bug (70). A run that ends here writes no map.
EXIT_OUT_OF_MEMORY = 75


def _out_of_memory_message(exc: MemoryError) -> str:
    """The stderr lines for a run stopped by ``EXIT_OUT_OF_MEMORY``."""
    from .analyze.base import MemoryPressureError

    if isinstance(exc, MemoryPressureError):
        return (
            f"hypergumbo: error: stopped: out of memory. {exc}\n"
            "The run did not finish, and its behavior map was not written."
        )
    detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    return (
        f"hypergumbo: error: stopped: out of memory ({detail}).\n"
        "The run did not finish. HYPERGUMBO_MIN_MEMORY_MB (default 512) is the "
        "headroom in MB below which a run stops between files before memory "
        "runs out; a higher value stops it earlier."
    )


def main(argv: Optional[List[str]] = None) -> int:
    """Run one ``hypergumbo`` command; return its exit code.

    The exit-code chokepoint for a broken pipe: 141 for the whole CLI,
    whichever stream broke and wherever (history: WI-nidun).
    ``_main`` parses and dispatches. Whichever way it ends -- a return, a
    ``BrokenPipeError`` from anywhere in it (a command's output, the
    did-you-mean refusal, the safety net's own message), or a
    ``SystemExit`` (argparse's ``--help`` and usage errors, which swallow
    the write error and exit) -- both standard streams are flushed here,
    while the failure can still be answered, rather than at interpreter
    shutdown, where it becomes exit 120 and an "Exception ignored" line
    (INV-vopuh, WI-lubig). A broken stream answers 141 and is pointed at
    /dev/null (``_silence_broken_std_streams``); a healthy one keeps the
    command's answer, and a ``SystemExit`` propagates unchanged.
    """
    # SIGUSR1 reports progress for the whole command instead of killing it
    # (run_status.install_sigusr1); the caller's handler is back on return.
    sigusr1 = run_status.install_sigusr1()
    try:
        try:
            result = _main(argv)
        except BrokenPipeError:
            _silence_broken_std_streams()
            return EXIT_BROKEN_PIPE
        except KeyboardInterrupt:
            # Ctrl-C is the user's decision, not a failure to trace: one
            # line, and the status a shell reports for an interrupted
            # program. An output file is published only when complete
            # (``_publish_when_complete``), so none is left half-written.
            _say_on_stderr("hypergumbo: interrupted; nothing more was written.")
            _silence_broken_std_streams()
            return EXIT_INTERRUPTED
        except SystemExit:
            code = _silence_broken_std_streams()
            if code:
                return code
            raise
        return _silence_broken_std_streams() or result
    finally:
        run_status.restore_sigusr1(sigusr1)


def _main(argv: Optional[List[str]]) -> int:
    """Parse ``argv``, declare the run's root, and dispatch (see ``main``)."""
    # Do NOT reset SIGPIPE to SIG_DFL (INV-vopuh). Python's default
    # disposition (SIG_IGN) turns a write to a closed pipe into a *catchable*
    # ``BrokenPipeError``. SIG_DFL would make an EPIPE on ANY pipe in the
    # process fatal with signal 13 (exit 141, zero output) — including the
    # ``transformers`` safetensors-conversion *background thread* that fires
    # during ``model.encode()`` (sketch_embeddings.py), silently killing
    # ``sketch`` regardless of where the main thread was. Exiting quietly
    # under ``hypergumbo explain | head`` is handled instead by ``main``,
    # which answers a ``BrokenPipeError`` on either stream with 141.

    parser = build_parser()

    # Handle default sketch mode: if no subcommand given, insert "sketch"
    if argv is None:
        argv = sys.argv[1:]

    # Handle --help --all: show all subcommand help panels
    if ("--help" in argv or "-h" in argv) and "--all" in argv:
        print_all_help(parser)
        return 0

    subcommands = _registered_subcommands(parser)

    # Accept --debug in any position (WI-balij). Strip it here so
    # `hypergumbo sketch . --debug` and `hypergumbo --debug sketch .` both
    # work — argparse otherwise rejects --debug after the subcommand because
    # it's only registered on the root parser.
    debug_flag = False
    if "--debug" in argv:
        debug_flag = True
        argv = [a for a in argv if a != "--debug"]

    # Accept --backend in any position and translate it to the backend env
    # var the gate reads (e.g. HYPERGUMBO_RUST_ANALYZER; WI-vozof). The gate
    # itself knows how to honour either signal; this path is CLI-side sugar
    # so `hypergumbo survey . --backend rust-analyzer` works identically to
    # `HYPERGUMBO_RUST_ANALYZER=1 hypergumbo survey .`. Matches the --debug
    # stripping pattern so the flag works in any position relative to the
    # subcommand.
    #
    # The choice is checked and applied in ``_dispatch``
    # (``_apply_backend_choice``), after the run's root is declared and
    # before the command runs: a backend whose integration package (e.g.
    # ``hypergumbo-lang-rust-analyzer``, an optional extra) or binary is
    # missing exits with a clear error there, not at first engagement, so
    # the user's mental model ("--backend rust-analyzer ran, so the SCIP
    # backend ran") is corrected before any analysis (WI-jinoh / BUG-06).
    argv, backend_choices = _strip_backend_flag(argv, parser)

    # If the first positional doesn't name a known subcommand AND clearly
    # isn't a path (no path separators, no leading dot/tilde, doesn't exist
    # on disk), the user probably mistyped a subcommand. Surface that with a
    # Did-you-mean suggestion instead of silently inserting "sketch" and
    # reporting "path does not exist" (WI-balij).
    if argv and argv[0] not in subcommands and not argv[0].startswith("-"):
        candidate = argv[0]
        looks_like_subcommand_attempt = (
            "/" not in candidate
            and "\\" not in candidate
            and not candidate.startswith(".")
            and not candidate.startswith("~")
            and not Path(candidate).exists()
        )
        if looks_like_subcommand_attempt:
            import difflib
            close = difflib.get_close_matches(
                candidate, sorted(subcommands), n=3, cutoff=0.5,
            )
            print(
                f"hypergumbo: error: '{candidate}' is not a valid subcommand.",
                file=sys.stderr,
            )
            if close:
                print(
                    f"  Did you mean: {', '.join(close)}?",
                    file=sys.stderr,
                )
            print(
                "  Run 'hypergumbo --help' to see the full list.",
                file=sys.stderr,
            )
            return 2

    # If no args, or first arg is not a subcommand (and not a flag), use sketch mode
    if not argv or (argv[0] not in subcommands and not argv[0].startswith("-")):
        argv = ["sketch"] + list(argv)

    args = parser.parse_args(argv)

    # Unify the positional `path` and the `--path` flag (WI-munuv).
    # Subcommands that called _add_path_argument accept both forms;
    # this collapses them into a single args.path so cmd functions
    # don't need to know which form was used. Setting both is a user
    # error (ambiguous intent).
    if hasattr(args, "_path_flag"):
        pos = getattr(args, "path", None)
        flag = args._path_flag
        if pos is not None and flag is not None:
            print(
                "hypergumbo: error: provide either positional <path> "
                "OR --path, not both",
                file=sys.stderr,
            )
            return 2
        args.path = pos if pos is not None else (
            flag if flag is not None else "."
        )

    if not hasattr(args, "func"):  # pragma: no cover
        parser.print_help()  # pragma: no cover
        return 1  # pragma: no cover

    # THE RUN'S ROOT IS DECLARED BEFORE ANYTHING CAN START A PROGRAM: the
    # repository holding the directory the command names
    # (``tool_path.set_analysis_root``), so every launch of the run, the
    # --backend binary check first among them, keeps out of it whatever
    # directory a caller then asks git or a probe about. Nothing above this
    # point starts a program (``test_probe_trap_repositories``'s order pin
    # lists what sits here). A name that cannot be resolved (a symlink
    # loop: ``_unresolvable_path``, or ``resolve`` raising) ends here in one
    # line and exit 2. Restored exactly, on every exit path,
    # the backend choice's own exits included.
    from .tool_path import restore_analysis_root, set_analysis_root
    named = getattr(args, "path", None)
    unresolvable = _unresolvable_path(named) if isinstance(named, str) else None
    if unresolvable is None:
        try:
            previous_root = set_analysis_root(Path(named) if isinstance(named, str) else None)
        except (RuntimeError, OSError) as exc:
            unresolvable = str(exc)
    if unresolvable is not None:
        print(f"hypergumbo: error: cannot resolve the path {named!r}: {unresolvable}",
              file=sys.stderr)
        return 2
    try:
        return _dispatch(args, backend_choices, debug_flag)
    finally:
        restore_analysis_root(previous_root)


def _unresolvable_path(named: str) -> Optional[str]:
    """Why ``named`` cannot be resolved (a symlink loop), or None.

    Asked of ``os.stat`` before the root is declared, because the answer of
    ``Path.resolve`` differs by version: up to 3.12 non-strict ``resolve``
    raises on a loop, from 3.13 it returns a path. ``os.stat`` fails with
    ``ELOOP`` on every version. Any other failure (``ENOENT`` for a path
    that does not exist, ``ENOTDIR``) is not this refusal: it returns None and
    the command reports such a path itself. ``_main`` keeps a guard for
    ``resolve`` raising as well.
    """
    try:
        os.stat(named)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return exc.strerror or "too many levels of symbolic links"
    return None


def _commands_that_analyse() -> "frozenset[Callable[[argparse.Namespace], int]]":
    """The command functions that may analyse the repository they are given.

    Each can start the type-checker backends, so each asks first
    (``backend_consent``). ``test_backend_consent_cli`` derives this set from
    the source: a command that calls an analysis entry point is in it.
    """
    return frozenset({
        cmd_sketch, cmd_run, cmd_slice, cmd_search, cmd_routes, cmd_explain,
        cmd_test_coverage, cmd_dead_code_maybe, cmd_repeat_finder, cmd_symbols,
        cmd_io_boundaries, cmd_verify_claims,
    })


def _dispatch(args: argparse.Namespace, backend_choices: list[str], debug_flag: bool) -> int:
    """Run the parsed command under the root ``_main`` declared (see ``_main``)."""
    import logging

    from .tool_path import analysis_root

    # The --backend choice's binary check is a --version probe, handed the
    # declared root like every probe of the run (it then skips a PATH entry
    # inside the repository holding the named directory).
    for backend_choice in backend_choices:
        _apply_backend_choice(backend_choice, analysis_root())

    # A backend that runs the repository's code needs an answer before the
    # command looks for a cached survey: which backends run is part of that
    # cache's key. With --input nothing is analysed, so nothing is asked.
    # The worker settings are read before anything is analysed: read first
    # inside a pass, a bad value only crashed that pass, and the run
    # finished at exit 0 without the languages that fork (WI-jakih).
    if args.func in _commands_that_analyse():
        from .forked_workers import check_settings

        try:
            check_settings()
        except ValueError as exc:
            print(f"hypergumbo: error: {exc}", file=sys.stderr)
            return 2

    if args.func in _commands_that_analyse() and not getattr(args, "input", None):
        from .backend_consent import BackendConsentNeeded, settle_code_running_backends

        try:
            settle_code_running_backends(Path(args.path).resolve())
        except BackendConsentNeeded as exc:
            print(f"hypergumbo: error: {exc}", file=sys.stderr)
            return 2

    # Configure logging if --debug is set (in any position)
    if debug_flag or getattr(args, "debug", False):
        logging.basicConfig(
            level=logging.DEBUG,
            format="[%(name)s] %(levelname)s: %(message)s",
            stream=sys.stderr,
        )

    # ADR-0004 §"Installed dependency source": --trace-deps holds for this one
    # command (``discovery.resolve_trace_deps`` reads it for the analysis AND
    # the results-cache key) and is cleared on every exit path below.
    from .discovery import set_trace_deps_override
    set_trace_deps_override(getattr(args, "trace_deps", None))
    try:
        result = args.func(args)
        # ADR-0047 ruling 9's offer is NOT made here (WI-kipid): a prompt
        # after every subcommand would block the end of a long analysis the
        # user may have walked away from, and ask about something unrelated
        # to the command. init-catalogs, the catalogue command, makes it.
        # ``main`` flushes both streams after this returns, while a closed
        # downstream pipe can still be answered with 141 (INV-vopuh).
        return result
    except CatalogueError as exc:
        # A catalogue file -- a taint file, an I/O overlay, a function summary
        # or framework file from a user's channel -- did not parse or had the
        # wrong shape. Same chokepoint posture as SubstrateError below: exit 2
        # with the loader's message, which names the file. Without it a family
        # whose command did not catch its own error would surface through the
        # safety net as an "internal error" (exit 70), which reads as a bug
        # in hypergumbo rather than a mistake in the user's file.
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except SubstrateError as exc:
        # A --input substrate failed the strict load (INV-sozop / WI-jukah /
        # INV-gapib): convert the typed failure to a clean rc=2 + message for
        # every consumer at one chokepoint, rather than a raw traceback or a
        # silent rc=0 "No X found". (Typed rc=2 for input problems; the general
        # unexpected-error safety net is the `except Exception` handler below,
        # WI-himas.)
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except MemoryError as exc:
        # The machine ran out of memory (the guard's MemoryPressureError, or
        # an allocation that failed). Not a bug, so not the safety net's 70,
        # and not contained anywhere on the run's path: a partial map written
        # at exit 0 would read as a repository with no calls. One message naming
        # where and how much, and a code of its own.
        print(_out_of_memory_message(exc), file=sys.stderr)
        return EXIT_OUT_OF_MEMORY
    except BrokenPipeError:
        # The downstream reader closed a pipe (e.g. ``... | head``). Not an
        # internal error: ``main`` answers it with 141 (a reader leaving
        # mid-output is not a clean completion; under a shell pipeline the
        # reader's own exit status dominates anyway, unless ``pipefail`` is
        # set). Listed before ``except Exception`` so the safety net below
        # never turns it into 70.
        raise
    except Exception as exc:  # deliberate top-level safety net (WI-himas)
        # A top-level catch-all so an *unanticipated* error surfaces
        # as a clean message + rc=70 instead of a raw Python traceback dumped at
        # the user. Under --debug the original exception is re-raised so the
        # full traceback is available for diagnosis. Expected/typed failures are
        # handled by the specific excepts above; this catches only the genuinely
        # unexpected. `except Exception` (not BaseException) deliberately lets
        # SystemExit (argparse --help / parse errors) and KeyboardInterrupt
        # (Ctrl-C) propagate normally.
        if debug_flag or getattr(args, "debug", False):
            raise
        environment = _environment_message(exc)
        if environment is not None:
            # A full disk, an exceeded quota, a read-only file system, a
            # refused permission: the machine's condition, not a bug, so not
            # 70 and not "This is a bug" (which sends the reader to the code).
            print(environment, file=sys.stderr)
            return EXIT_ENVIRONMENT
        print(
            f"hypergumbo: internal error: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        print(
            "This is a bug; re-run with --debug for a full traceback.",
            file=sys.stderr,
        )
        return EXIT_INTERNAL_ERROR
    finally:
        set_trace_deps_override(None)



def _refuse_module_form() -> int:
    """Answer ``python -m hypergumbo_core.cli`` with exit 2, not a silent 0.

    Without a ``__main__`` block this spelling would import the module, run
    no command and exit 0 with empty output, which a JSON-consuming driver
    reads as "no findings" (WI-burol). The module entry point is
    ``python -m hypergumbo_core`` (``__main__.py``); keeping it the ONLY one,
    this spelling refuses and names it instead of becoming a second alias.
    """
    print(
        "hypergumbo: `python -m hypergumbo_core.cli` runs no command. "
        "Use `python -m hypergumbo_core <command> ...` "
        "(or the `hypergumbo` console script).",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":  # pragma: no cover - subprocess-only (test_cli_module_form.py)
    sys.exit(_refuse_module_form())
