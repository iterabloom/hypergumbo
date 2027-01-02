# SPDX-License-Identifier: AGPL-3.0-or-later
"""Analyzer orchestration + the stable analyzer-dispatch import points.

Analyzer *discovery* delegates to the canonical decorator-based registry in
analyze/registry.py (ADR-0012) — ``get_analyzers`` /
``clear_analyzer_cache`` are thin pass-throughs. But this module also houses
the *orchestrator*: ``run_all_analyzers`` runs the registered analyzers via a
parallel ``ThreadPoolExecutor`` dispatch, stamps the config fingerprint,
filters by file presence, runs the file-symbol / anchor synthesis passes,
normalizes paths, backfills missing ``stable_id`` values
(``populate_kind_stable_ids``), dedups edges, and merges the dependency
manifest — so it is not a pure facade. Each analyzer runs inside
``_run_costed`` on its pool worker, which reads the pass's own-thread CPU time
there (WI-nuvam: wall time under the pool overlaps and inflates with
contention, see ``pass_clock``) and hands the cost to
``collect_analyzer_result``, the per-pass chokepoint that stamps it with the
emitted-count counters, silence reason and count of edge endpoints that are
not node ids (``edge_target.stamp_non_id_edge_endpoints``) before
serialization, backfills
``Symbol.origin_run_id``, and accounts for every pass as an AnalysisRun or a
skip (synthesizing a run, with a warning, for a producer that emitted output
without one). An analyzer that raises is recorded as a crashed pass and the run continues
(§17 fail-open) -- except a ``CatalogueError``, a catalogue file that does not
parse, which would fail identically on every run and is re-raised for the CLI
to report with exit 2, and memory exhaustion (``MemoryError``, the guard's
``MemoryPressureError`` among them), which every later pass would meet too:
no queued analyzer starts after it (``_run_unless_stopped``: the worker that
meets it stops the queue itself, before the main thread knows) and it is
re-raised for the CLI to stop the run with ``EXIT_OUT_OF_MEMORY``. It provides the stable import points used by commands/survey.py and
partial_install_warnings.py.

Import points:
    - commands/survey.py: ``from ..analyze.all_analyzers import run_all_analyzers``
    - partial_install_warnings.py: ``from .analyze.all_analyzers import get_analyzers``
"""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..discovery import (
    DEFAULT_EXCLUDES,
    analyzer_file_budget,
    get_file_index,
    set_global_on_file_skipped,
)
from ..ir import (
    AnalysisRun, Edge, PASS_VERSION, Symbol, UsageContext,
    _compute_usage_context_id, _default_config_fingerprint, compute_config_fingerprint,
)
from ..limits import Limits
from ..memory_forecast import TYPE_CHECKERS
from ..memory_headroom import MemoryPressureError
from ..memory_reservations import checkers_done, released_at_the_end
from ..pass_silence import (
    NO_CANDIDATE_FILES,
    UNREPORTED,
    derive_silence_reason,
    silence_reason_for_candidates,
)
from ..pass_clock import PassClock, PassCost
from ..run_status import worker_pass
from ..pool_threads import pool_threads
from ..paths import normalize_path
from ..yaml_catalogs import CatalogueError
from .base import (
    populate_kind_stable_ids,
    synthesize_file_anchors_for_node_bearing_paths,
    synthesize_file_anchors_for_paths,
    synthesize_file_symbols_for_dangling_edges,
)
from .edge_target import stamp_non_id_edge_endpoints
from .file_records import repoint_file_references
if TYPE_CHECKING:
    from ..import_scope import ImportScope
    from ..scip.sites import SiteTable

from .registry import (
    RegisteredAnalyzer,
    clear_registry,
    ensure_discovered,
    get_all_analyzers as _registry_get_all,
)


def get_analyzers() -> list[RegisteredAnalyzer]:
    """Get all registered analyzers (triggers discovery on first call).

    Returns list of RegisteredAnalyzer objects from the canonical registry.
    """
    ensure_discovered()
    return list(_registry_get_all())


def clear_analyzer_cache() -> None:
    """Clear the analyzer cache and registry. For testing only."""
    clear_registry()


def stamp_analyzer_config_fingerprint(result: Any, analyzer: Any) -> None:
    """Orchestrator chokepoint that stamps a producer-identity
    config_fingerprint onto the run of any analyzer that bypasses
    ``TreeSitterAnalyzer._analyze_body``.

    Tree-sitter analyzers that run the inherited ``analyze()`` self-stamp via
    ``_stamp_config_fingerprint`` (hashing the richer class+grammar+globs
    dict). The rest — override-``analyze()`` subclasses (go, java, js_ts,
    json, csharp, toml, xml, make, yaml_ansible, manifest_targets,
    play-routes) and bare ``@register_analyzer`` functions (python, html, the
    rust-analyzer SCIP path) — build their ``AnalysisRun`` by hand and never
    call it, so without this stamp each would keep the constant
    ``_default_config_fingerprint`` sentinel and share one cache key with
    every other such pass (INV-lidul).

    This is the analyzer analogue of the linker registry's
    ``_stamp_config_fingerprint``: the ``RegisteredAnalyzer`` (in scope at the
    orchestrator loop, unlike inside ``collect_analyzer_result``) is the only
    producer handle available — ``AnalysisResult`` carries no analyzer
    instance, so the digest keys on the registration identity. Guarded on the
    default sentinel so the self-stamped analyzers are never overwritten, and
    a new override analyzer is covered without registering anywhere (WI-mipul).
    """
    run = getattr(result, "run", None)
    if run is None or run.config_fingerprint != _default_config_fingerprint():
        return
    func = analyzer.func
    run.config_fingerprint = compute_config_fingerprint({
        "func": f"{func.__module__}.{getattr(func, '__qualname__', func.__name__)}",
        "name": analyzer.name,
        "backend": analyzer.backend,
        "languages": list(analyzer.languages),
    })


def collect_import_scopes(
    result: Any, into: dict[str, "ImportScope"], repo_root: Path,
) -> None:
    """Gather one analyzer's per-file import tables under repo-relative paths.

    The tables are what a linker knows about a file beyond its symbols and
    edges (ADR-0064, piece b); ``AnalysisResult.import_scopes`` says what they
    hold. Keys are normalised the way symbol paths are below (an analyzer may
    report an absolute path), so a linker finds a file's table under the path
    its symbols carry. The first table for a path is kept: two producers of
    one file do not overwrite each other by arrival order. A skipped result
    hands over nothing.
    """
    if getattr(result, "skipped", False):
        return
    root_prefix = normalize_path(str(repo_root)).rstrip("/") + "/"
    for path, scope in getattr(result, "import_scopes", {}).items():
        normed = normalize_path(path)
        if normed.startswith(root_prefix):
            normed = normed[len(root_prefix):]
        into.setdefault(normed, scope)


def collect_site_references(
    result: Any, into: "SiteTable", repo_root: Path,
) -> None:
    """Gather one analyzer's site table (``AnalysisResult.site_references``)
    under repo-relative paths, normalised as :func:`collect_import_scopes`
    normalises its keys; the first table for a path is kept, and a skipped
    result hands over nothing."""
    if getattr(result, "skipped", False):
        return
    root_prefix = normalize_path(str(repo_root)).rstrip("/") + "/"
    for path, sites in getattr(result, "site_references", {}).items():
        normed = normalize_path(path)
        if normed.startswith(root_prefix):
            normed = normed[len(root_prefix):]
        into.setdefault(normed, sites)


def collect_analyzer_result(
    result: Any,
    analysis_runs: list[dict],
    all_symbols: list[Symbol],
    all_edges: list[Edge],
    all_usage_contexts: list[UsageContext],
    limits: Limits,
    analyzer_name: str = "",
    cost: PassCost | None = None,
) -> None:
    """Collect results from an analyzer into the aggregated lists.

    The one per-pass chokepoint every analyzer result passes through.

    Args:
        result: The analyzer result (an ``AnalysisResult``, or a duck-typed
            equivalent)
        analysis_runs: List to append run metadata to
        all_symbols: List to append symbols to
        all_edges: List to append edges to
        all_usage_contexts: List to append usage contexts to
        limits: Limits object to track skipped passes
        analyzer_name: The dispatching analyzer's registration name, used to
            record a ``skipped_passes`` entry when the result carries no run
            (WI-didil). Optional; when empty, a ``run=None`` result is
            drained but not recorded as a skip.
        cost: The pass's wall + own-thread CPU time, measured ON THE WORKER
            that ran it (``_run_costed``) and stamped here, at the chokepoint,
            before ``to_dict()`` snapshots the run (WI-nuvam). ``None`` leaves
            ``cpu_ms`` unmeasured (serialized ``null``), which is what a direct
            caller that did not time the pass gets.
    """
    # A result with no run, unless it carries output (below), is an analyzer
    # that produced nothing (WI-didil). It reaches here — rather than being
    # short-circuited by the file-presence pre-filter
    # (_filter_by_file_presence) — when its declared language is absent from
    # the taxonomy or it is an opt-in backend that stayed off (rust_analyzer).
    # Every catalog pass must end up as an AnalysisRun or a skip, so this
    # branch records a skip rather than returning silently. The reason
    # honours a self-declared ``skip_reason`` (e.g. rust_analyzer's "backend
    # not enabled") and otherwise falls back to "no files matched" — the same
    # wording the pre-filter uses (a bare ``run=None`` result is a no-input
    # analyzer). Symbols/edges are still drained fail-open.
    if result.run is None:
        # FIRST, the productive case: a producer that emitted output without
        # a run. Draining it below would record it in neither analysis_runs
        # nor skipped_passes, so a pass that SUCCEEDED would be visible
        # nowhere in the catalog (WI-didag).
        #
        # Recording it as a SKIP would be a lie — it plainly ran. So synthesize
        # the AnalysisRun the producer should have supplied and re-enter
        # through the normal path, which drains the output, stamps the
        # counters and the silence reason, and backfills origin_run_id. This
        # run IS serialized, so the origin_run_id FK resolves; minting an id
        # for a run nobody serializes would be a fabrication. Output proves
        # the pass ran, and an AnalysisRun is the honest record of a pass that
        # ran.
        #
        # The warning names it a producer defect rather than absorbing it, so
        # the real fix — attach the run at the source — stays visible.
        if analyzer_name and (result.symbols or result.edges):
            synthetic = AnalysisRun.create(
                pass_id=analyzer_name, version=PASS_VERSION,
            )
            synthetic.warnings.append(
                f"UserWarning: {analyzer_name} emitted "
                f"{len(result.symbols)} symbol(s) and {len(result.edges)} "
                f"edge(s) without an AnalysisRun; the orchestrator "
                f"synthesized one so the pass is accounted for (WI-didag). "
                f"The producer should return AnalysisResult(run=...)."
            )
            result.run = synthetic
            collect_analyzer_result(
                result, analysis_runs, all_symbols, all_edges,
                all_usage_contexts, limits, analyzer_name=analyzer_name,
                cost=cost,
            )
            return
        all_symbols.extend(result.symbols)
        all_edges.extend(result.edges)
        all_usage_contexts.extend(getattr(result, "usage_contexts", []))
        # Only a genuinely-empty result (no run, no output) is a skip. The
        # productive case is handled above; reaching here means the producer
        # emitted nothing at all.
        produced_nothing = not result.symbols and not result.edges
        if analyzer_name and produced_nothing:
            self_declared = (
                getattr(result, "skip_reason", "")
                if getattr(result, "skipped", False)
                and getattr(result, "skip_reason", "")
                else ""
            )
            # WI-dukoh: the CODE follows the same self-declare-or-fall-back
            # rule as the prose, and the fallback is deliberately asymmetric.
            # The prose falls back to "no files matched" because a bare
            # run=None result IS a no-input analyzer by construction; the code
            # falls back to NO_CANDIDATE_FILES only on that same branch, and a
            # producer that self-declared prose WITHOUT a code falls back to
            # UNREPORTED rather than inheriting the prose's certainty. It said
            # something the axis cannot read, which is not the same as saying
            # the repository had no files.
            reason = self_declared or "no files matched"
            code = (
                (getattr(result, "skip_reason_code", "") or UNREPORTED)
                if self_declared
                else NO_CANDIDATE_FILES
            )
            limits.skipped_passes.append({
                "pass": analyzer_name,
                "reason": reason,
                "silence_reason": code,
            })
        return

    # Check if analyzer was skipped (optional deps missing). AnalysisResult
    # always has `skipped`; getattr tolerates duck-typed results (`result: Any`).
    is_skipped = getattr(result, "skipped", False)
    skip_reason = getattr(result, "skip_reason", "")

    if is_skipped:
        limits.skipped_passes.append({
            "pass": result.run.pass_id,
            "reason": skip_reason,
            # WI-dukoh: an unconverted producer reads as UNREPORTED -- "it did
            # not classify itself" -- never as a manufactured majority answer.
            "silence_reason": (
                getattr(result, "skip_reason_code", "") or UNREPORTED
            ),
        })
    else:
        # INV-gizik / INV-pitab: stamp per-pass productivity counters at the
        # universal analyzer chokepoint, BEFORE to_dict() snapshots the run.
        # result.symbols/result.edges are this analyzer's direct output. Covers
        # inherited-_analyze_body, override-analyze, and function-registered
        # analyzers in one site (the same chokepoint as the origin_run_id /
        # config_fingerprint stamps).
        result.run.nodes_emitted = len(result.symbols)
        result.run.edges_emitted = len(result.edges)
        # WI-nuvam: the pass's own cost, measured on its worker thread.
        if cost is not None:
            cost.stamp(result.run)
        # INV-bikaj: stamp WHY this pass emitted nothing, at the same
        # chokepoint as the counters it is derived from. Only what is certain
        # from the counters — an analyzer that read files and produced nothing
        # is `unreported`, never `no_candidate_files`, because it plainly had
        # candidates.
        _derived = derive_silence_reason(
            files_analyzed=result.run.files_analyzed,
            nodes_emitted=result.run.nodes_emitted,
            edges_emitted=result.run.edges_emitted,
        )
        # Only a pass BODY can know it looked for its construct and found
        # none, which is why derive_silence_reason refuses to infer
        # NO_CANDIDATE_CONSTRUCT -- a reason invented on the producer's behalf
        # is a fabricated disclosure. So a body that set a reason keeps it;
        # assigning unconditionally here would overwrite the only producer
        # able to say it. The one exception is "" -- a pass that EMITTED has
        # no silence to explain, and NOT APPLICABLE is not the body's to
        # override (WI-finij).
        if _derived == "" or not result.run.silence_reason:
            result.run.silence_reason = _derived
        # An endpoint written by hand that is not shaped like an id becomes a
        # boundary node finalize cannot attribute to this pass (edge_target's
        # docstring). This is the last place the pass and its edges are
        # still together, so count them here, on the run that is serialized.
        stamp_non_id_edge_endpoints(result.run, result.symbols, result.edges)
        analysis_runs.append(result.run.to_dict())
        # WI-mosil central origin_run_id backstop. Direct-constructor analyzers
        # (toml/json/wgsl/sql and any future ones that build Symbols by hand
        # rather than through _analyze_body) leave Symbol.origin_run_id='' — a
        # sentinel that resolves to no AnalysisRun, breaking the node->AR join.
        # This is the single point where every analyzer's symbols meet their run,
        # so stamp the run's execution_id onto any Symbol the producer left
        # unstamped (the chokepoint fix, not a per-analyzer sweep). Pure fill:
        # a value a multi-pass producer already set is preserved. Edges are not
        # backfilled — Edge.__post_init__ already requires a non-empty
        # origin_run_id (WI-higap), so none can reach here empty.
        _run_exec_id = getattr(result.run, "execution_id", "")
        if _run_exec_id:
            for sym in result.symbols:
                if not sym.origin_run_id:
                    sym.origin_run_id = _run_exec_id
        all_symbols.extend(result.symbols)
        all_edges.extend(result.edges)
        all_usage_contexts.extend(getattr(result, "usage_contexts", []))

    # Drain per-run failed_files into the cross-analyzer Limits (runs in
    # both the skipped and non-skipped branches: a partial-skip analyzer
    # may still have recorded files before bailing).
    for ff in getattr(result.run, "failed_files", []):
        limits.add_failed_file(
            path=ff["path"],
            reason=ff["reason"],
            analyzer=result.run.pass_id,
        )


def _filter_by_file_presence(
    analyzers: list[RegisteredAnalyzer],
    profile: dict | None,
    limits: Limits,
) -> list[RegisteredAnalyzer]:
    """Drop analyzers whose languages have zero files in the profile.

    WI-jadig / INV-manov lifecycle policy ("file-presence pre-filter"): an
    analyzer is short-circuited only when **every** language it declares is
    in the taxonomy's ``LANGUAGE_EXTENSIONS`` (so the profile actually
    checked for it) **and** none of those languages appear in
    ``profile.languages`` with ``files > 0``. In that case the dispatcher
    records a ``skipped_passes`` entry with reason ``"no files matched"``
    and does not invoke the analyzer's function — saving the wall-clock
    cost of opening a parser / walking the FileIndex / building an empty
    tree for a pass with no input.

    Analyzers whose declared languages are NOT in the taxonomy (the
    ``no_taxonomy_spec`` state: ``gitignore``, ``requirements``,
    ``play-routes``, ``yaml_ansible``, ...) and analyzers that declare NO
    language (``manifest_targets``, ``languages == []``) are dispatched
    unconditionally — the profile has no opinion about them, so the safe
    default is to let the analyzer self-determine via its own file walk.
    An empty ``languages`` stays empty: inflating it into ``{name}`` would
    check the profile for a language it never counted (WI-juzig).

    When ``profile`` is ``None`` the filter is a no-op (callers outside the
    full ``run_behavior_map`` pipeline don't have a profile to consult).
    """
    if profile is None:
        return analyzers
    from ..taxonomy import LANGUAGE_EXTENSIONS
    known_langs = set(LANGUAGE_EXTENSIONS)
    profile_langs = profile.get("languages") or {}
    retained: list[RegisteredAnalyzer] = []
    for analyzer in analyzers:
        analyzer_langs = set(analyzer.languages)
        # Defensive dispatch when the analyzer declares no language, or any
        # declared language is outside the taxonomy — the profile didn't
        # count files for those, so we can't tell whether it has work.
        if not analyzer_langs or not analyzer_langs <= known_langs:
            retained.append(analyzer)
            continue
        any_with_files = any(
            (profile_langs.get(lang) or {}).get("files", 0) > 0
            for lang in analyzer_langs
        )
        if any_with_files:
            retained.append(analyzer)
        else:
            limits.skipped_passes.append({
                "pass": analyzer.name,
                "reason": "no files matched",
                # The one skip the ORCHESTRATOR can classify with certainty:
                # it just read the profile and found zero files for every
                # language this analyzer declares. WI-dukoh.
                "silence_reason": NO_CANDIDATE_FILES,
            })
    return retained


def _run_costed(func: Any, *args: Any, **kwargs: Any) -> tuple[Any, PassCost]:
    """Run one analyzer and measure it ON THE THREAD THAT RUNS IT (WI-nuvam).

    This is what the pool submits, so the clock starts and stops inside the
    worker. ``thread_time`` is per-thread: read on the orchestrating thread,
    which only waits on the futures, it would report ~0 for every pass.
    An analyzer that raises propagates unchanged; its crash is recorded by the
    caller and there is no run to cost.
    """
    clock = PassClock()
    result = func(*args, **kwargs)
    return result, clock.read()


def _run_named(
    name: str, func: Any, *args: Any, file_budget: int | None = None, **kwargs: Any,
) -> tuple[Any, PassCost]:
    """``_run_costed`` with the thread named for the run-status heartbeat,
    under ``file_budget`` files (``max_files``, WI-fomid: enforced in
    ``discovery.find_files``, so it binds analyzers that take no argument)."""
    with worker_pass(name), analyzer_file_budget(file_budget):
        return _run_costed(func, *args, **kwargs)


def _run_unless_stopped(
    stop: threading.Event, name: str, func: Any, *args: Any, **kwargs: Any,
) -> tuple[Any, PassCost]:
    """``_run_named``, unless an analyzer of this run has run out of memory.

    The worker that meets memory exhaustion sets ``stop`` before the error
    leaves it, and every analyzer checks it before starting. Cancelling the
    queue from the main thread alone is not enough: the main thread hears of
    the error only when it collects that result, and a free worker takes the
    next queued analyzer at once, so whether it started depended on which
    thread ran first. One not started raises ``MemoryPressureError`` too, so
    the main thread stops the run whichever of the two it collects first."""
    if stop.is_set():
        raise MemoryPressureError(f"{name} not started: an earlier pass ran out of memory")
    try:
        return _run_named(name, func, *args, **kwargs)
    except MemoryError:
        stop.set()
        raise


def _refuse_if_too_heavy(repo_root: Path, max_files: int | None) -> None:
    """Ask ``memory_forecast`` for a caller other than the survey, which has asked."""
    from ..discovery import DEFAULT_EXCLUDES, FileIndex, get_file_index
    from ..memory_forecast import refuse_if_too_heavy

    index = get_file_index() or FileIndex.build(repo_root, excludes=list(DEFAULT_EXCLUDES))
    refuse_if_too_heavy(repo_root, index.all_files(), max_files=max_files)


def _tell_when_the_type_checkers_end(running: "list[Future[Any]]") -> None:
    """The run needs less memory from then on (``memory_reservations``)."""
    left = len(running)
    lock = threading.Lock()

    def one_ended(_future: "Future[Any]") -> None:
        nonlocal left
        with lock:
            left -= 1
            last = left == 0
        if last:
            checkers_done()

    for future in running:
        future.add_done_callback(one_ended)


@released_at_the_end
def run_all_analyzers(
    repo_root: Path,
    max_files: int | None = None,
    profile: dict | None = None,
    import_scopes: dict[str, "ImportScope"] | None = None,
    site_references: "SiteTable | None" = None,
    memory_asked: bool = False,
) -> tuple[
    list[dict],  # analysis_runs
    list[Symbol],  # all_symbols
    list[Edge],  # all_edges
    list[UsageContext],  # all_usage_contexts
    Limits,  # limits
    dict[str, list[Symbol]],  # captured_symbols (for linkers)
    object | None,  # merged dependency manifest
]:
    """Run all registered analyzers and collect their results.

    Triggers entry-point discovery, then iterates all registered analyzers
    in priority order. Handles supports_max_files, capture_symbols_as,
    result collection, and edge deduplication.

    Args:
        repo_root: Repository root path
        max_files: Optional max files per analyzer
        profile: Optional repo profile dict (the ``behavior_map["profile"]``
            block). When supplied, the dispatcher applies WI-jadig's
            file-presence pre-filter: an analyzer is dispatched only when
            at least one of its declared ``languages`` has ``files > 0`` in
            ``profile.languages``; otherwise it's recorded in
            ``limits.skipped_passes`` with reason ``"no files matched"`` and
            not invoked.
        import_scopes: Optional dict the caller owns; filled with every
            analyzer's per-file import tables (``collect_import_scopes``) for
            the caller to hand to the linkers. An out-parameter, so the
            returned tuple keeps its shape.
        site_references: Optional dict the caller owns; filled the same way
            with every analyzer's site table (``collect_site_references``).
        memory_asked: The caller has asked ``memory_forecast`` already. Any
            other caller is refused here when the run would run out of memory
            (``RunWouldNotFitError``).

    Returns:
        Tuple of (analysis_runs, all_symbols, all_edges, all_usage_contexts,
        limits, captured_symbols, dependency_manifest) where captured_symbols
        is a dict mapping capture names to symbol lists (e.g., {"c": [...],
        "java": [...]} for the JNI linker) and dependency_manifest is a
        merged DependencyManifest from all analyzers (or None).
    """
    if not memory_asked:
        _refuse_if_too_heavy(repo_root, max_files)
    ensure_discovered()

    analysis_runs: list[dict] = []
    all_symbols: list[Symbol] = []
    all_edges: list[Edge] = []
    all_usage_contexts: list[UsageContext] = []
    limits = Limits()
    limits.max_files_per_analyzer = max_files
    captured_symbols: dict[str, list[Symbol]] = {}
    dep_manifests: list = []

    # Wire global callback so find_files() reports skipped files to limits
    def _on_file_skipped(path: Path, size_bytes: int, reason: str) -> None:
        limits.add_truncated_file(str(path), size_bytes, reason)

    set_global_on_file_skipped(_on_file_skipped)

    # Run all analyzers in parallel using threads.  Tree-sitter (C
    # extension) and file I/O release the GIL, so threads provide real
    # parallelism for the expensive parts of each analyzer.
    analyzers = list(_registry_get_all())
    analyzers = _filter_by_file_presence(analyzers, profile, limits)
    pool_size = pool_threads(len(analyzers))
    out_of_memory = threading.Event()

    with ThreadPoolExecutor(max_workers=pool_size) as pool:
        futures = {}
        for analyzer in analyzers:
            kwargs: dict[str, Any] = {}
            if analyzer.supports_max_files and max_files is not None:  # pragma: no cover
                kwargs["max_files"] = max_files
            future = pool.submit(
                _run_unless_stopped, out_of_memory, analyzer.name,
                analyzer.get_func(), repo_root,
                file_budget=max_files, **kwargs,
            )
            futures[future] = analyzer
        _tell_when_the_type_checkers_end(
            [future for future, analyzer in futures.items() if analyzer.name in TYPE_CHECKERS])

        # Collected in SUBMISSION order (the registry's: priority, then
        # name), never in the order the threads finish. ``all_symbols``,
        # ``all_edges`` and ``analysis_runs`` are output, and a consumer that
        # keeps the first or the last holder of a name reads the list order:
        # collected as-completed, two runs of one tree disagreed (WI-sadod).
        # ``result()`` blocks until that analyzer is done; the pool is drained
        # before the ``with`` block exits either way.
        for future, analyzer in futures.items():
            try:
                result, cost = future.result()
            except CatalogueError:
                # NOT fail-open: a catalogue file that does not parse -- a
                # user's library_signatures.d or dataflow_patterns.d file --
                # would fail the same way for every run, and recording it as
                # one crashed pass would emit a map with the whole language
                # missing and exit 0. Re-raised so the CLI reports the file
                # with exit 2, like a broken file read outside the pool.
                raise
            except MemoryError:
                # NOT fail-open either: memory exhaustion (a
                # MemoryPressureError from the guard between files, or a
                # MemoryError) is the machine's, and every later pass meets
                # it too. Contained, the run wrote a partial map at exit 0
                # that read as a repository without calls. No queued
                # analyzer starts into the same shortage (the worker set
                # ``out_of_memory`` already); the queue is dropped here, and
                # the CLI stops the run with its own code.
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except Exception as exc:
                # §17 fail-open (WI-madal L3): a single analyzer raising must
                # not abort the whole run. Record it pass-level and continue so
                # the behavior map is still emitted with partial results.
                limits.record_crashed_pass(analyzer.name, exc)
                continue

            # INV-lidul / WI-mipul: stamp a producer-identity config_fingerprint
            # for the override-analyze / function-registered cohort that bypasses
            # _analyze_body. Must run before collect_analyzer_result captures
            # result.run.to_dict(). Guarded on the default sentinel, so the
            # self-stamped analyzers are untouched.
            stamp_analyzer_config_fingerprint(result, analyzer)

            collect_analyzer_result(
                result, analysis_runs, all_symbols, all_edges, all_usage_contexts,
                limits, analyzer_name=analyzer.name, cost=cost,
            )

            if import_scopes is not None:
                collect_import_scopes(result, import_scopes, repo_root)
            if site_references is not None:
                collect_site_references(result, site_references, repo_root)

            # Capture symbols for linkers (e.g., JNI needs c_symbols and java_symbols)
            if analyzer.capture_symbols_as and not result.skipped:
                captured_symbols[analyzer.capture_symbols_as] = list(result.symbols)

            # Collect dependency manifests for tier classification of boundary nodes
            if not result.skipped and getattr(result, "dependency_manifest", None) is not None:
                dep_manifests.append(result.dependency_manifest)

    # Deduplicate edges by ID (some analyzers may produce duplicate edges)
    seen_edge_ids: set[str] = set()
    deduped_edges: list[Edge] = []
    for edge in all_edges:
        if edge.id not in seen_edge_ids:
            seen_edge_ids.add(edge.id)
            deduped_edges.append(edge)
    all_edges = deduped_edges

    # WI-ramuv: synthesize real file Symbols for any edge endpoint matching
    # ``make_file_id`` shape that has no producer-side Symbol. Without this,
    # ``ir.create_boundary_nodes`` would treat these dangling endpoints as
    # external boundaries even though the file is first-party. Doing it
    # here at the orchestrator chokepoint covers every analyzer in one
    # place and obviates per-analyzer fixes.
    # Emit a real AnalysisRun for this synthesis pass and stamp its
    # execution_id into the synthesized file Symbols' origin_run_id, so the
    # node->AnalysisRun JOIN resolves rather than meeting an empty
    # origin_run_id (synthetic:F1, WI-dizir/WI-mosil). The run is recorded
    # even when synthesis produces no Symbols (WI-tivif, below).
    _file_synth_run = AnalysisRun.create(  # nosec B106 — pass_id is a pass identifier, not a password (bandit B106 false-positives on any "pass*" funcarg)
        pass_id="orchestrator_file_symbol_synthesis", version=PASS_VERSION,
        config_fingerprint=compute_config_fingerprint(
            {"pass_id": "orchestrator_file_symbol_synthesis"}
        ),
    )
    _file_synth_clock = PassClock()
    # A reference to a file lands on the file Symbol its path already has
    # (INV-movor): it never makes the synthesis below mint a second node for
    # that path in the referrer's choice of language slot.
    repoint_file_references(all_symbols, all_edges, repo_root=repo_root)
    _synth_file_symbols = synthesize_file_symbols_for_dangling_edges(
        all_symbols, all_edges, repo_root=repo_root,
        origin_run_id=_file_synth_run.execution_id,
    )
    if _synth_file_symbols:
        all_symbols.extend(_synth_file_symbols)
    # WI-dagif (file-anchor:F1): after the dangling-edge pass, mint a file
    # anchor for every path that has content nodes but still no file anchor,
    # so the contains tree has a reachable file root (the containment
    # linker's span-based pass then roots top-level members at it). Runs
    # after the dangling pass so its anchors count as already-present, and
    # shares the one synthesis AnalysisRun. These paths already carry content
    # nodes, so they are already in commands/survey.py's content_source_paths and their
    # anchors cannot empty the Additional-Files surface.
    _synth_node_anchors = synthesize_file_anchors_for_node_bearing_paths(
        all_symbols, repo_root=repo_root,
        origin_run_id=_file_synth_run.execution_id,
    )
    if _synth_node_anchors:
        all_symbols.extend(_synth_node_anchors)
    # Anchor every Additional-Files candidate (config/doc file) that still
    # lacks a node so the `additional_file_centrality_scores` keys are real
    # node paths (the WI-rajod subset invariant; file-anchor:F1). This
    # depends on commands/survey.py computing content_source_paths from CONTENT nodes
    # only (file-anchor:F4): counting file anchors there would re-subtract
    # these bare leaf anchors from the Additional-Files surface. Selection
    # (candidate filter + language) lives here because base.py cannot import
    # taxonomy/discovery/sketch without a cycle; minting stays in base.
    _synth_candidate_anchors: list[Symbol] = []
    _af_file_index = get_file_index()
    if _af_file_index is not None:
        from ..sketch import ADDITIONAL_FILES_EXCLUDES
        from ..taxonomy import additional_file_candidates, get_language
        _content_paths = {s.path for s in all_symbols if s.kind != "file" and s.path}
        _af_excludes = list(DEFAULT_EXCLUDES) + ADDITIONAL_FILES_EXCLUDES
        _af_path_lang = {
            str(_c.relative_to(repo_root)): get_language(_c)
            for _c in additional_file_candidates(
                repo_root, _af_file_index.all_files(), _content_paths, _af_excludes,
            )
        }
        _synth_candidate_anchors = synthesize_file_anchors_for_paths(
            all_symbols, _af_path_lang, repo_root=repo_root,
            origin_run_id=_file_synth_run.execution_id,
        )
        if _synth_candidate_anchors:
            all_symbols.extend(_synth_candidate_anchors)
    _total_file_synth = (
        len(_synth_file_symbols) + len(_synth_node_anchors)
        + len(_synth_candidate_anchors)
    )
    # INV-gizik: this synthesis pass bypasses both analyzer + linker
    # chokepoints; stamp its duration + node count (it emits only Symbols).
    # WI-tivif: recorded whether or not it minted an anchor. It mints one
    # anchor per path that needs one, so emitting none means it found none.
    _file_synth_clock.read().stamp(_file_synth_run)
    _file_synth_run.nodes_emitted = _total_file_synth
    if not _total_file_synth:
        _file_synth_run.silence_reason = silence_reason_for_candidates([])
    analysis_runs.append(_file_synth_run.to_dict())

    # Normalize paths: some analyzers produce absolute paths instead of
    # paths relative to repo_root.  Stripping the repo_root prefix ensures
    # consistent tier classification, test-file detection, and
    # machine-independent output.
    root_prefix = normalize_path(str(repo_root)).rstrip("/") + "/"
    for sym in all_symbols:
        normed = normalize_path(sym.path)
        if normed.startswith(root_prefix):
            sym.path = normed[len(root_prefix):]
    for uc in all_usage_contexts:
        normed = normalize_path(uc.path)
        if normed.startswith(root_prefix):
            uc.path = normed[len(root_prefix):]
            # The id hashes the path: minted again from the relative one, or
            # it would name the folder the tree was analysed in.
            uc.id = _compute_usage_context_id(
                uc.path, uc.span.start_line, uc.context_name, uc.position,
            )
    # INV-buhur: producers that record failures from deep helper functions
    # may not have repo_root in scope, so they may emit absolute paths.
    # Normalize here for consistency with sym.path / uc.path treatment.
    for ff in limits.failed_files:
        normed = normalize_path(ff.path)
        if normed.startswith(root_prefix):
            ff.path = normed[len(root_prefix):]

    # INV-sotiv: fill missing Symbol.stable_id — a table kind (file, module,
    # variable, class, ...) by its per-kind formula, every other kind with a
    # language by the backstop floor key (see populate_kind_stable_ids). Runs
    # after path normalisation so the file-path identity component is
    # repo-relative. Producers that already computed a stable_id keep
    # priority.
    populate_kind_stable_ids(all_symbols)

    # Clear global callback to avoid leaking state
    set_global_on_file_skipped(None)

    # Merge dependency manifests from all analyzers
    merged_manifest = None
    if dep_manifests:
        from ..supply_chain import DependencyManifest
        merged_manifest = DependencyManifest.merge(dep_manifests)

    return (
        analysis_runs, all_symbols, all_edges, all_usage_contexts,
        limits, captured_symbols, merged_manifest,
    )
