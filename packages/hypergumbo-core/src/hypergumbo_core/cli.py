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

Where the rest is
-----------------
- :mod:`.cli_parser` declares the subcommands and their flags, with
  :mod:`.cli_arguments` (argument types, shared flags) and :mod:`.cli_help`
  (how the help is laid out).
- :mod:`.commands` holds the ``cmd_*`` handlers, one module per command or
  family. :mod:`.commands.survey` documents the analysis pipeline.
- This module keeps ``main``: what happens to argv before a command runs, the
  ``--backend`` flag, and the exit codes. It also imports the linker modules,
  which registers them, and re-exports the names of the modules above.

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

Why This Design
---------------
- Subcommand dispatch keeps each operation isolated and testable
- Default sketch mode optimizes for the common "quick overview" use case
- run_survey() is separate from cmd_run() for testability
- Read commands (slice, search, explain, ...) work from a persisted survey:
  :mod:`.commands.substrate` says how each gets one, and which do not
"""
# ruff: noqa: F401, RUF100 - most names here are imported for others to import
import argparse
import errno
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, List, Optional

from . import cli_arguments, cli_help, cli_parser, commands, run_status
from .backend_selection import RUST_ANALYZER_ENV_VAR, resolve_rust_analyzer_optin
from .cli_help import print_all_help
from .cli_parser import _registered_subcommands, build_parser
from .commands.backends import BACKEND_CHOICES, _BACKEND_LANGUAGES
from .commands.coverage import cmd_test_coverage
from .commands.dead_code import cmd_dead_code_maybe
from .commands.explain import cmd_explain
from .commands.io_boundaries import cmd_io_boundaries
from .commands.repeat_finder import cmd_repeat_finder
from .commands.routes import cmd_routes
from .commands.search import cmd_search
from .commands.sketch import cmd_sketch
from .commands.slice import cmd_slice
from .commands.survey import cmd_run
from .commands.symbols import cmd_symbols
from .commands.verify_claims import cmd_verify_claims
from .survey_io import SubstrateError
from .yaml_catalogs import CatalogueError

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

# Names this module does not use itself. They are part of its surface all the
# same: tests, scripts and other modules import them from here.
import functools
import gc
import json
import math
import resource
import shutil
from collections import Counter
from collections.abc import Collection, Set as AbstractSet
from rich.table import Table
from typing import (
    Final,
    Iterable,
    Mapping,
    NamedTuple,
    Sequence,
    TYPE_CHECKING,
    TypeVar,
    cast,
)

from . import __version__
from .analyze.all_analyzers import run_all_analyzers
from .analyze.base import (
    dedup_logical_synthetic_identities,
    is_exported_from_modifiers,
    populate_synthetic_class_b_identity,
    split_within_file_stable_id_collisions,
    widen_route_stable_ids,
)
from .axis_meta_keys import call_family_edge_types
from .build_grammars import build_all_grammars, check_grammar_availability
from .candidates import every_site_tied, of_one_callable
from .catalog import get_default_catalog, is_available, suggest_passes_for_languages
from .catalogue_home import (
    materialize_catalogue_home,
    user_catalogue_home,
    user_channel_files,
    user_overlay_paths,
)
from .catalogue_inventory import build_inventory
from .cli_arguments import (
    DEFAULT_SKETCH_TOKENS,
    INPUT_HELP,
    INPUT_HELP_DISCOVER_ONLY,
    _add_input_argument,
    _add_io_catalogue_flags,
    _add_minimal_argument,
    _add_path_argument,
    _add_trace_deps_argument,
    _backend_trust_name,
    _load_config_or_exit,
    _nonneg_int_arg,
    _positive_int_arg,
    _positive_result_limit,
    _positive_token_budget,
    _reject_unknown_choice,
    _trace_deps_arg,
    _unit_interval_arg,
)
from .cli_help import (
    GroupedSubcommandHelpFormatter,
    HELP_GROUP_LABELS,
    _HypergumboParser,
    _get_subparsers_by_group,
    _set_subparser_group,
    _verify_claims_boundary_vocabulary_help,
)
from .commands.backends import (
    _RUST_NEEDS_AN_ANSWER,
    _backend_from_now_on,
    _rust_may_be_set_up,
    cmd_backend_agreement,
    cmd_install_backend,
    cmd_install_rust_analyzer,
    cmd_trust_backend,
    cmd_uninstall_rust_analyzer,
)
from .commands.cache import _cache_clear_repo, cmd_cache_clear, cmd_cache_status
from .commands.cache_housekeeping import (
    _ARCHIVE_PARTIAL_SUFFIX,
    _DEFAULT_CACHE_MAX_GB,
    _DEFAULT_HONK_GB,
    _DEFAULT_SOFT_DELETE_SKETCHES_GB,
    _DEFAULT_SOFT_DELETE_SURVEYS_GB,
    _EVICTION_GRACE_SECONDS,
    _EVICTION_SCRATCH_PREFIX,
    _SOFT_DELETE_SKETCHES_DIR,
    _SOFT_DELETE_SURVEYS_DIR,
    _SURVEY_ARTIFACT_NAMES,
    _archive_entry,
    _cache_entries_of,
    _collect_evictable_entries,
    _entry_contents,
    _env_gb_to_bytes,
    _format_size,
    _get_cache_base,
    _get_cache_max_bytes,
    _get_dir_size,
    _get_honk_threshold_bytes,
    _get_soft_delete_caps,
    _housekeep_cache,
    _list_repo_breakdown,
    _maybe_evict_cache,
    _maybe_honk_cache,
    _prune_soft_deleted,
)
from .commands.catalogs import (
    _is_large_directory,
    _maybe_offer_repo_tier_examples,
    cmd_catalog,
    cmd_catalog_inventory,
    cmd_config,
    cmd_init_catalogs,
    cmd_trust_catalogues,
)
from .commands.compact import cmd_compact
from .commands.coverage import (
    _TEST_COVERAGE_PER_LANGUAGE_CAVEATS,
    _TEST_COVERAGE_RECALL_DISCLAIMER,
    _test_coverage_caveats,
)
from .commands.dead_code import _REACHABILITY_EDGE_TYPES
from .commands.dead_code_evidence import (
    CrossLanguageHits,
    _CONFIG_PSEUDO_LANG,
    _DEAD_CODE_CALLABLE_KINDS,
    _FFI_DECORATOR_FRAGMENTS,
    _FFI_MODIFIER_EXACT,
    _bare_type_name,
    _bfs_reachable,
    _call_fact_values,
    _compute_cross_language_hits,
    _compute_ffi_signature_flag,
    _compute_path_shape_boost,
    _takes_argument_count,
    call_evidence_groups,
    production_callables,
    tied_overload_hops,
    unresolved_call_hops,
    value_reference_hops,
)
from .commands.explain import (
    _EXPLAIN_EDGE_LABELS,
    _ExplainEdgeRow,
    _estimate_tokens,
    _explain_edge_labels,
    _extract_source_lines,
    _print_edge_provenance,
    _render_explain_edge_sections,
)
from .commands.extras import (
    EMBEDDINGS_REQUIREMENT,
    _backend_row,
    _embedding_models_cached,
    _embeddings_ready,
    _embeddings_version_ok,
    _extras_components,
    _fetch_embedding_models,
    _get_embeddings_version,
    _install_embeddings_impl,
    _install_grammars,
    _is_embeddings_available,
    _is_grammars_available,
    _pretty_extras_name,
    _skipped_extras,
    _uninstall_embeddings_impl,
    _uninstall_grammars,
    cmd_add_extras,
    cmd_build_grammars,
    cmd_install_embeddings,
    cmd_install_gitleaks,
    cmd_remove_extras,
    cmd_uninstall_embeddings,
    cmd_uninstall_gitleaks,
)
from .commands.handler_slices import (
    _DEFAULT_MAX_HANDLER_SLICES,
    _HANDLER_SLICE_HUB_THRESHOLD,
    _HANDLER_SLICE_MAX_FILES,
    _HANDLER_SLICE_MAX_HOPS,
    _emit_handler_slices,
    _extract_route_info,
    _handler_slice_filename,
    _is_route_marker,
    _is_route_symbol,
)
from .commands.io_boundaries import (
    _UNTRACED_FIRST_PARTY_LABEL,
    _UNTRACED_GROUP_LABELS,
    _format_io_caller,
    _print_io_boundaries_by_file,
    _print_io_boundaries_by_type,
    _print_unsupported_languages_notice,
    _print_untraced_disclosure,
    _rehydrate_io_boundary_edges,
    _relativize,
)
from .commands.io_catalogs import (
    _ResolvedIoCatalogs,
    _disclose_io_overlays,
    _loaded_catalogue_files,
    _notice_omitted_community,
    _opted_in_repo_overlays,
    _partition_community_overlays,
    _resolve_io_catalogs as _resolve_io_catalogs,
    _resolve_io_overlay_layers,
    _split_community_overlays,
    _split_named_taint_files,
    _warn_community_overlays,
    _warn_default_overlays,
    _warn_in_progress_catalogs,
    _warn_overlay_only_catalogs,
)
from .commands.jank import cmd_jank
from .commands.output import (
    _extract_path_from_symbol_id,
    _format_symbol_display_name,
    _print_output_summary,
    _read_view_wants_json,
    _sanitize_filename_part,
    _write_out_file,
    add_schema_envelope,
)
from .commands.repeat_finder import (
    RepeatFindings,
    _ALWAYS_COMPARED_KINDS,
    _FUNCTION_KINDS,
    _build_repeat_cluster,
    _cluster_complexity,
    _cluster_repeats,
    _emit_repeat_finder_json,
    _emit_repeat_finder_text,
    _no_shape_groups,
    _print_no_shape_groups,
    _print_repeat_buckets,
    _print_repeat_cluster,
    _repeat_compares,
    _repeat_span_start,
)
from .commands.routes import (
    HTTP_METHODS,
    _RELATED_ENDPOINT_KINDS,
    _count_related_endpoint_kinds,
    _route_json_record,
)
from .commands.sketch import (
    _SURVEY_ARTIFACT_GLOBS,
    _find_git_root,
    _generate_sketch_filename,
    _get_or_generate_comparison_sketch,
    _glob_survey_artifacts,
    _in_shared_map_reads,
    _validate_require_sections,
)
from .commands.slice import (
    _apply_io_boundary_filter,
    _edge_from_dict,
    _handle_files_mode,
    _own_go_program_mains,
)
from .commands.substrate import (
    _CommandFn,
    _discover_input_file,
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)
from .commands.supply_chain_summary import (
    _DEPENDENCY_KINDS,
    _DERIVED_DIR_NAMES,
    _classify_symbols as _classify_symbols,
    _compute_supply_chain_summary,
    _find_derived_skipped,
    _is_installed_dir,
    _make_ecosystem_classifier,
)
from .commands.survey import (
    _FORCED_GC_MIN_GRAPH,
    _SurveyFn,
    _collect_if_large,
    _has_route_concept,
    _log_memory,
    _record_post_pass,
    _releases_file_index,
    _setup_locale_filtering,
    run_behavior_map as run_behavior_map,
    run_survey,
)
from .commands.symbols import (
    _SYMBOLS_COLUMN_PADDING,
    _SYMBOLS_DEFAULT_FILE_WIDTH,
    _SYMBOLS_DEFAULT_SYMBOL_WIDTH,
    _SYMBOLS_MAX_COL_WIDTH,
    _symbols_column_config,
    _symbols_population_line,
)
from .commands.taint_coverage import (
    _build_ddg_for_verify_claims,
    _census_languages,
    _higher_fidelity_backends_available,
    _languages_a_flow_can_be_in,
    _sink_zone_gaps,
    _taint_blind_reason,
    _taint_census_edges,
    _uncatalogued_code_languages,
)
from .commands.verify_claims import (
    _DST_REF_FIELDS,
    _VERIFY_CLAIMS_MAP_RECORD_LISTS,
    _VERIFY_CLAIMS_RECORD_FIELDS,
    _show_security_topic,
    _type_described,
    _verify_claims_map_shape_error,
    _verify_claims_record_field_error,
)
from .compact import (
    CompactConfig,
    DEFAULT_TIERS,
    format_compact_behavior_map,
    format_tiered_behavior_map,
    generate_tier_filename,
    parse_tier_spec,
)
# ``initializer_hops`` is also bound as ``_construction_initializer_edges``,
# the name the dead-code tests import.
from .construction import (
    construction_calls,
    initializer_hops as _construction_initializer_edges,
    runs_with_type_hops,
)
from .dead_code_structure import (
    call_family as _call_family,
    candidate_roots,
    confidence_order,
    name_mentions,
)
from .edge_types import is_inheritance_edge_record
from .entrypoints import (
    PROGRAM_START_KINDS,
    apply_rank_floor_and_cap,
    builds_go_module_binary,
    detect_entrypoint_candidates,
    detect_entrypoints,
    go_build_ignored,
    path_rank_penalties,
    request_ingress_entries,
)
from .finalize import FinalizeContext, _relativize_ir_paths, finalize
from .framework_patterns import (
    enrich_symbols,
    get_frameworks_dir,
    resolve_deferred_symbol_refs,
    strip_test_file_only_concepts,
)
from .gitleaks import (
    format_secret_warning,
    get_install_nag,
    install_gitleaks,
    is_gitleaks_available,
    scan_content_cached,
    uninstall_gitleaks,
)
from .import_scope import ImportScope
from .ir import (
    AnalysisRun,
    Edge,
    ExternalRef,
    PASS_VERSION,
    Symbol,
    apply_external_id_remap,
    compute_config_fingerprint,
    create_boundary_nodes,
    deduplicate_edges,
    is_external_boundary,
)
from .limits import Limits
from .linkers.registry import LinkerContext, run_all_linkers
from .metrics import compute_metrics
from .noise_filter import is_noise_symbol
from .partial_install_warnings import check_partial_install_warnings
from .pass_clock import PassClock
from .pass_metadata import build_pass_metadata
from .pass_silence import silence_reason_for_candidates
from .paths import is_test_node as _is_test_node
from .pipe_console import PipeConsole
from .profile import detect_profile
from .ranking import (
    STATIC_TEST_REACH_BLIND_SPOT,
    compute_raw_in_degree,
    compute_symbol_mention_centrality_batch,
    rank_symbols,
)
from .record_dicts import select_dicts
from .repo_tier_offer import maybe_offer_repo_tier_examples
from .routes import is_route, method_token, protocol_method_token, route_of
from .rust_analyzer_install import is_rust_analyzer_available, uninstall_rust_analyzer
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
from .schema import (
    DEAD_CODE_MAYBE_SCHEMA_VERSION,
    READ_VIEW_SCHEMA_VERSION,
    REPEAT_FINDER_SCHEMA_VERSION,
    identity_digest,
    new_behavior_map,
)
from .selection.filters import is_excluded_kind
from .sketch import (
    ConfigExtractionMode,
    SketchStats,
    display_representativeness_table,
    generate_sketch,
)
from .slice import (
    AmbiguousEntryError,
    SliceQuery,
    prefer_definitions,
    qualified_name_ends_with,
    raise_if_ambiguous,
    rank_slice_nodes,
    slice_graph,
)
from .supply_chain import (
    DERIVED_PATH_PATTERNS,
    FileClassification,
    classify_file,
    collect_first_party_package_names,
    collect_in_tree_packages,
    declaration_ecosystem,
    detect_package_roots,
    format_vendored_disclosure,
    own_package_name,
    vendored_analysed_summary,
)
from .survey_io import CANONICAL_SURVEY_FILENAME, find_survey_in_dir, load_substrate
from .tier_filter import apply_tier_filter
from .tool_path import neutral_directory
from .user_config import LayeredConfig


#: The modules whose names this one re-exports.
_REEXPORTED_MODULES = (
    cli_arguments,
    cli_help,
    cli_parser,
    commands.backends,
    commands.cache,
    commands.cache_housekeeping,
    commands.catalogs,
    commands.compact,
    commands.coverage,
    commands.dead_code,
    commands.dead_code_evidence,
    commands.explain,
    commands.extras,
    commands.handler_slices,
    commands.io_boundaries,
    commands.io_catalogs,
    commands.jank,
    commands.output,
    commands.repeat_finder,
    commands.routes,
    commands.search,
    commands.sketch,
    commands.slice,
    commands.substrate,
    commands.supply_chain_summary,
    commands.survey,
    commands.symbols,
    commands.taint_coverage,
    commands.verify_claims,
)


class _CliModule(ModuleType):
    """Sets a replaced name where it is looked up, not only here.

    A caller that replaces a name of ``hypergumbo_core.cli`` (a test's patch,
    ``scripts/allowlist_trace``) means the command line to use the replacement,
    and a function looks its globals up in the module that defines it.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name.startswith("__"):
            return
        for module in _REEXPORTED_MODULES:
            if name in vars(module):
                setattr(module, name, value)


sys.modules[__name__].__class__ = _CliModule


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
