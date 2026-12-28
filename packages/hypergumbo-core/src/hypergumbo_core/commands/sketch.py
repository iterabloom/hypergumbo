# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo sketch``: the token-budgeted Markdown overview (the default command).

The sketch itself is built by :mod:`hypergumbo_core.sketch`. This module reads
the arguments, caches the result per budget, compares it with two larger
sketches (4x and 16x the budget) for the representativeness table, and scans
the output for secrets.
"""
import argparse
import functools
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, cast

from ..cli_arguments import DEFAULT_SKETCH_TOKENS, _reject_unknown_choice
from ..gitleaks import (
    format_secret_warning,
    get_install_nag,
    is_gitleaks_available,
    scan_content_cached,
)
from ..safety_zones import SafetyZoneViolation, cache_write, tmp_artifact_rmtree
from ..sketch import (
    ConfigExtractionMode,
    SketchStats,
    display_representativeness_table,
    generate_sketch,
)
from .output import _print_output_summary
from .substrate import _CommandFn, _load_command_substrate, _restores_declaration
from .survey import _setup_locale_filtering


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


def _validate_require_sections(require_sections: "list[str] | None") -> int | None:
    """Validate ``sketch --require-section`` names (WI-furop / INV-fabov).

    Each value must name a real sketch section; a typo (``Key Sympols``) or a
    wrong case (``key symbols``) otherwise silently buys no budget guarantee.
    Returns ``None`` when every name is valid (or the list is empty/None);
    otherwise returns exit code 2 after printing the first offender's error.
    """
    from ..sketch import VALID_SKETCH_SECTIONS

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
        from ..sketch import shared_map_reads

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
        from ..sketch import _find_readme_path
        from ..sketch_embeddings import (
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
    from ..sketch_embeddings import _get_results_cache_dir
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
