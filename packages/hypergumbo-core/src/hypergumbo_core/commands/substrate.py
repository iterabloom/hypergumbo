# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a read command gets the survey it works from.

Read commands (slice, search, explain, ...) work from a persisted survey:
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

``--input`` names a survey file; otherwise the cached one is looked up
(``_discover_input_file``). ``compact`` requires ``--input``, so it neither
looks up a cached survey nor runs one.
"""
import functools
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional, TypeVar, cast

from ..survey_io import (
    CANONICAL_SURVEY_FILENAME,
    SubstrateError,
    find_survey_in_dir,
    load_substrate,
)
from .survey import run_survey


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
        from ..sketch_embeddings import _get_results_cache_dir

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
    (``test_declared_test_inputs.py`` checks the pairing on the command
    modules' source).
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from ..declared_test_inputs import active_declaration, install_declaration

        previous = active_declaration()
        try:
            return fn(*args, **kwargs)
        finally:
            install_declaration(previous)

    return cast(_CommandFn, wrapper)


def _load_command_substrate(path: "Path | str") -> Dict[str, Any]:
    """``load_substrate`` for a CLI command, with the map's declared test
    inputs put into effect for the rest of that command. Call it only from a
    function decorated with :func:`_restores_declaration`; anything else uses
    ``survey_io.reading_substrate``."""
    from ..declared_test_inputs import declaration_from_map, install_declaration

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
