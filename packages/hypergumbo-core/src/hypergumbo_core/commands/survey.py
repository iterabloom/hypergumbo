# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo survey``: run the full analysis and write the behavior map.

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
   predicates classify their files as test input; declared directories are
   disclosed on stderr, and when that file exists the declaration (even an
   empty one) is recorded in ``supply_chain_summary.declared_test_inputs``.
   ``main`` installs the per-command ``--trace-deps`` override
   (``set_trace_deps_override``) and clears it on every exit path.
1. **Analyzers** run independently across 100+ languages
   (``run_all_analyzers``). Cross-file usage-context references are then
   resolved (``resolve_deferred_symbol_refs``) and every id and path is made
   repo-relative (``_relativize_ir_paths``).
2. **Producer merge** (ADR-0057 §3, ``merge_producer_records``): when two
   producers analyzed the same declarations (tree-sitter ``rust`` with the
   SCIP ``rust_analyzer`` arm, ``python`` with ``scip_python``,
   ``javascript`` with ``scip_typescript``, ``go`` with ``scip_go``, or
   ``java`` and ``kotlin`` with ``scip_java``), their
   records fold into one symbol per declaration. A producer with no merge
   declaration is refused, not passed through.
3. **Framework enrichment** (ADR-3aaa): ``refine_frameworks`` checks
   manifest-detected frameworks against import edges, ``enrich_symbols``
   attaches YAML-pattern concepts (route, model, ...), the analyzers' route
   markers that ``drop_unevidenced_route_markers`` finds no web framework
   declared or imported for are removed with their edges, and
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
   (ADR-0043 §6): it runs after both filters, boundary synthesis and
   ranking, and moves the stub edges another edge answered, with the
   placeholder nodes only they used, to ``superseded_stubs``. Metrics,
   entrypoints and ``request_ingress`` (every request handler, taken before
   the entrypoint rank floor and cap; read by verify-claims' unseeded-ingress
   disclosure) are added to the map after it, then the per-handler slices of
   step 9 are written, then ``supply_chain_summary`` is added.
9. **Side outputs**: budget-tier files (``--budgets``), per-handler forward
   slices in ``<stem>.slices/`` next to the map (``_emit_handler_slices``,
   which also indexes each slice in the map's ``features`` array, except a
   route marker's slice that holds nothing but the marker),
   and a ``sketch_precomputed`` block embedded in the map so a later
   ``sketch`` can skip recomputing its inputs. ``--compact`` then replaces
   the main output with its compact projection.
10. **Stderr summaries**, just before the write: validator violations,
    silent / skipped / unaccounted passes and falsified pass dependencies
    (``emit_*`` calls), and files whose analysis raised
    (``failed_file_summary``).

After a survey, ``cmd_run`` evicts stale cache entries
(``_maybe_evict_cache``, never the entry just written) before reporting the
cache footprint.

The linkers register when :mod:`hypergumbo_core.all_linkers` imports their
modules. This module imports it, so ``run_survey`` runs every linker whichever
module its caller took it from.
"""
import argparse
import functools
import gc
import os
import resource
import sys
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING, TypeVar, cast

from .. import all_linkers  # noqa: F401 - registers the linkers run_survey runs
from .. import run_status
from ..analyze.all_analyzers import run_all_analyzers
from ..analyze.base import (
    dedup_logical_synthetic_identities,
    populate_synthetic_class_b_identity,
    split_within_file_stable_id_collisions,
    widen_route_stable_ids,
)
from ..cli_arguments import _load_config_or_exit
from ..compact import (
    CompactConfig,
    DEFAULT_TIERS,
    format_compact_behavior_map,
    format_tiered_behavior_map,
    generate_tier_filename,
    parse_tier_spec,
)
from ..entrypoints import (
    apply_rank_floor_and_cap,
    detect_entrypoint_candidates,
    request_ingress_entries,
)
# finalize() is the single pre-serialization reconcile point (ADR-0043 §6).
# _relativize_ir_paths belongs to finalize sub-step 1; it is imported here for
# run_survey's two calls (Phase B, and again after the linkers).
from ..finalize import (
    FinalizeContext,
    _relativize_ir_paths,
    finalize,
    without_retired_placeholders,
)
from ..framework_patterns import (
    enrich_symbols,
    resolve_deferred_symbol_refs,
    strip_test_file_only_concepts,
)
from ..import_scope import ImportScope
from ..ir import (
    AnalysisRun,
    PASS_VERSION,
    Symbol,
    apply_external_id_remap,
    compute_config_fingerprint,
    create_boundary_nodes,
    deduplicate_edges,
)
from ..linkers.registry import LinkerContext, run_all_linkers
from ..memory_reservations import released_at_the_end
from ..metrics import compute_metrics
from ..noise_filter import is_noise_symbol
from ..partial_install_warnings import check_partial_install_warnings
from ..pass_clock import PassClock
from ..pass_metadata import build_pass_metadata
from ..pass_silence import silence_reason_for_candidates
from ..profile import detect_profile
from ..ranking import (
    compute_raw_in_degree,
    compute_symbol_mention_centrality_batch,
    rank_symbols,
)
from ..safety_zones import user_out_mkdir, user_out_open_json_dump
from ..schema import new_behavior_map
from ..supply_chain import detect_package_roots, format_vendored_disclosure
from ..survey_io import CANONICAL_SURVEY_FILENAME
from ..tier_filter import apply_tier_filter
from .cache_housekeeping import _cache_entries_of, _get_cache_base, _housekeep_cache
from .handler_slices import _DEFAULT_MAX_HANDLER_SLICES, _emit_handler_slices
from .output import _print_output_summary
from .supply_chain_summary import (
    _classify_symbols,
    _compute_supply_chain_summary,
    _find_derived_skipped,
    _make_ecosystem_classifier,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..scip.sites import SiteTable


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
    from ..discovery import detect_locale_dirs, set_locale_excludes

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
        from ..reproducible import reproducible_timestamp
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


# _relativize_ir_paths lives in finalize.py (it is finalize sub-step 1's logic, run at
# Phase B below, again after the linkers, and as an idempotent backstop inside
# finalize()). Imported at the top.


# RCT-pinned surface — see tests/test_rct_public_api_pinned.py before changing parameter names or defaults.
_SurveyFn = TypeVar("_SurveyFn", bound=Callable[..., Any])


def _releases_file_index(fn: _SurveyFn) -> _SurveyFn:
    """Release what a run keeps for the whole process, on EVERY exit path of ``fn``.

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
            TraceDeps, set_active_trace_deps, set_file_index, set_max_file_bytes,
        )

        previous_declaration = active_declaration()
        try:
            return fn(*args, **kwargs)
        finally:
            set_file_index(None)
            # Kept, the size limit would drop another repository's larger
            # files from the next analysis, and nothing would say so.
            set_max_file_bytes(None)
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
@released_at_the_end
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

    # Shared catalogue files that arrived since the last analysis change what
    # this one reports: said here, once per batch (``shared_files_notice``).
    from ..shared_files_notice import announce as _announce_shared_files
    _announce_shared_files()

    # Default to cache directory if no explicit output path provided
    if out_path is None:
        from ..repo_cache import _get_results_cache_dir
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
    from ..arbitration import policy_from_config
    _config = _load_config_or_exit(repo_root)
    _arbitration_policy = policy_from_config(_config)
    # ADR-0004 point 10: the test-input directories this repository declares
    # in its .hypergumbo.toml classify as test code for every consumer of the
    # test predicates in this run. Installed even when empty, so nothing from
    # an earlier analysis in this process survives into this one; the
    # decorator restores the previous declaration on every exit path.
    from ..declared_test_inputs import (
        declaration_for_repo, declared_summary, format_declared_disclosure,
        install_declaration,
    )
    from ..user_config import project_config_path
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
    from ..paths import _path_rule_reason
    declared_test_inputs = (
        declared_summary(_declaration, file_index.all_files(), _path_rule_reason)
        if _has_project_config else None
    )
    _declared_disclosure = format_declared_disclosure(declared_test_inputs)
    if _declared_disclosure:
        print(_declared_disclosure, file=sys.stderr)

    # Asked before the first file is read: a run that would run out of memory
    # is refused, not stopped halfway (``memory_forecast``).
    from ..memory_forecast import refuse_if_too_heavy
    refuse_if_too_heavy(repo_root, file_index.all_files(), max_files=max_files)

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
        memory_asked=True,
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
    from ..analyze.merge_producers import (
        drop_stubs_no_backend_named,
        merge_producer_records,
    )
    _merge_report = merge_producer_records(
        all_symbols, all_edges, analysis_runs, usage_contexts=all_usage_contexts,
        policy=_arbitration_policy, site_references=site_references,
    )
    # A stub an analyzer wrote only for a backend to name, and that none
    # named, is no statement of anyone's: it goes before a linker reads it.
    drop_stubs_no_backend_named(all_edges)
    if _merge_report.merged:
        _log_memory(  # pragma: no cover - debug logging
            f"producer merge: {len(_merge_report.merged)} declarations folded "
            f"across {', '.join(_merge_report.languages)}; "
            f"{len(_merge_report.ambiguous)} left ambiguous"
        )

    # --trial-scip-index: what an index no backend reads says is added here,
    # against the merged records, and like them before the first consumer.
    # Only then: the module reads SCIP's format and needs protobuf for it.
    from ..supplied_index import TRIAL, supplied_backends
    if TRIAL in supplied_backends(repo_root):
        from ..scip.trial import add_trial_index
        add_trial_index(repo_root, all_symbols, all_edges, analysis_runs)

    # Refine framework list using import evidence (post-analysis validation).
    # Frameworks detected from manifests are cross-referenced against actual
    # import edges to distinguish production frameworks from dev/test-only ones.
    if profile.framework_mode == "auto":
        from ..profile import refine_frameworks
        profile = refine_frameworks(profile, all_edges, all_symbols, repo_root)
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
    from ..route_evidence import drop_unevidenced_route_markers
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
    from ..framework_patterns import (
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
    from ..paths import normalize_path as _norm_path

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
    from ..analyze.file_records import (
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
    from ..fingerprint import stamp_symbol_fingerprints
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
    # finalize took the answered stubs out of ``all_edges`` (the list it was
    # given) and their placeholder nodes out of the ranked list; the unranked
    # list follows, so everything computed below is over the survey's own set.
    all_symbols = without_retired_placeholders(all_symbols, _fin_ctx)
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
        answered_stubs=behavior_map["superseded_stubs"]["edges"],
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
    from ..sketch import (
        _extract_config_info, _extract_readme_description,
    )
    # Pre-extract sketch data (config, readme) if requested
    if include_sketch_precomputed:
        run_status.phase("Pre-computing sketch data: config")
        sketch_precomputed: dict[str, str | list[str] | None] = {}
        # Agent instruction files are never quoted (sketch._held_back): found
        # once here for the configuration. The README description is kept
        # even for an imported README, by owner decision.
        from ..agent_instructions import find_instruction_files

        held_back = frozenset(find_instruction_files(repo_root))

        try:
            sketch_precomputed["config_info"] = _extract_config_info(
                repo_root, held_back=held_back,
            )
        except Exception:  # pragma: no cover - graceful degradation
            sketch_precomputed["config_info"] = ""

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
        from ..discovery import DEFAULT_EXCLUDES
        from ..sketch import ADDITIONAL_FILES_EXCLUDES
        from ..taxonomy import additional_file_candidates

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
        from ..compact import TierInputs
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
                    from ..safety_zones import user_out_open_json_dump_gzip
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
    from ..spec_validator import emit_stderr_summary
    emit_stderr_summary(_fin_ctx.violations)

    # The CONSUMER half of the pass-silence axis (INV-bikaj, INV-nanon).
    # Stamping silence_reason makes the reason recordable; this line makes it
    # OBSERVED. Emitted next to
    # the validator summary and under the same discipline -- one line, stderr,
    # and silent when every pass produced output.
    from ..pass_silence import emit_silence_summary
    emit_silence_summary(behavior_map.get("analysis_runs", []))

    # The OTHER half of the same question (WI-dukoh, ADR-0056 W2). The line
    # above answers "this pass ran and emitted nothing -- why?"; this one
    # answers "this pass did not run at all -- why?". They are separate lines
    # because they are separate populations with separate denominators, and
    # merging them would make a pass that never ran look like a pass that
    # found nothing -- the absent-versus-empty substitution one level up.
    from ..pass_silence import emit_skip_summary
    emit_skip_summary(
        (behavior_map.get("limits") or {}).get("skipped_passes", []),
        ran=len(behavior_map.get("analysis_runs", [])),
    )

    # The files no pass could finish (an exception while reading one file
    # skips that file, not the pass): the same honesty, one level down.
    from ..analyze.base import failed_file_summary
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
    from ..analyze.registry import get_all_analyzers
    from ..pass_silence import census_silence, emit_unaccounted_warning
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
    from ..catalog import emit_falsified_dependency_summary, get_default_catalog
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
        from ..safety_zones import user_out_open_json_dump_gzip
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
