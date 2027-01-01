# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the SCIP-backed Rust backend.

This module wires three primitives into the hypergumbo-core
analyzer-registry surface:

1. :func:`hypergumbo_lang_rust_analyzer.gate.should_use_rust_analyzer_backend`
   gates the whole function on the user's opt-in + binary availability.
2. :func:`hypergumbo_lang_rust_analyzer.graceful_degrade.try_analyze_with_rust_analyzer`
   handles the actual shell-out + SCIP → IR translation and returns a
   :class:`ScipAttempt`. A failure carries a silence code (missing binary,
   non-zero exit, exit-0-with-no-index, undecodable blob) that this module
   turns into a coded skip; an empty index is a success (WI-luvud).
3. The stable-id parity HELPER is threaded inside
   :func:`~hypergumbo_lang_rust_analyzer.translate.translate_scip_to_hg`.
   It does not make the emitted Symbols deduplicable against the
   tree-sitter ``rust.py`` output: rust-analyzer supplies the identifier-
   token span and the helper needs the item span, so it abstains for every
   multi-line function and the SCIP-derived id stays (INV-dolud).
   Cross-pass dedup, and whether the two arms should share an identity at
   all, is an open question (WI-gojum).

Registration
------------
Registered as analyzer name ``"rust_analyzer"`` (distinct from
``rust.py``'s ``"rust"`` registration) so both analyzers coexist in
the registry: ``rust.py`` remains the default, this one only produces
output when the user opts in. Priority 45 (vs. the registry default
50) so the SCIP pass runs slightly earlier when active — not load-
bearing, just consistent with the "higher quality backend runs first"
convention.

When the gate returns False (no yes from ``--backend rust-analyzer``, a
truthy ``HYPERGUMBO_RUST_ANALYZER``, a per-repo trust record or the answer
to the CLI's question, or no working binary — see :mod:`.gate`), this
analyzer returns an :class:`AnalysisResult` marked ``skipped=True``
(``skip_reason="rust-analyzer backend not enabled"``) immediately. No file
walk, no indexing.
``rust.py`` takes care of Rust analysis in that case.

Provenance
----------
Successful SCIP-sourced Symbols carry ``origin="scip"`` from
:func:`~hypergumbo_core.scip.index.scip_index_to_symbols`.
Downstream tools can filter on ``symbol.origin`` to trust-weight SCIP-
derived symbols separately from tree-sitter-derived ones.

Run provenance (WI-didag): an ``AnalysisRun`` is minted before dispatch
and its ``execution_id`` is threaded into the translator, so every
emitted Symbol and Edge names a serialized run. The run returns with the
output, stamped with ``silence_reason_for_candidates(symbols)``; a run
that indexed nothing is not a skip (WI-luvud).

Diagnostics
-----------
When the backend IS enabled but a SCIP run produces zero ``origin='scip'``
edges despite the repo containing ``.rs`` files (rust-analyzer ran but its
index carries nothing usable), the analyzer emits a Python ``UserWarning``
through ``_emit_user_warning``. The same callable, wrapped by
``run_recording_log``, is the ``log`` passed to
``try_analyze_with_rust_analyzer``, so invoke and translate failures surface
as warnings too instead of being swallowed (history: WI-todon).
"""

from __future__ import annotations

import warnings
from collections.abc import Callable
from pathlib import Path

from hypergumbo_core.analyze.base import AnalysisResult, run_recording_log
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    as_emitted,
    register_analyzer,
)
from hypergumbo_core.ir import PASS_VERSION, AnalysisRun, Edge
from hypergumbo_core.scip.sites import SiteTable
from hypergumbo_core.supplied_index import take_supplied_index

from hypergumbo_lang_rust_analyzer.gate import should_use_rust_analyzer_backend
from hypergumbo_lang_rust_analyzer.graceful_degrade import (
    try_analyze_with_rust_analyzer,
)
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    silence_reason_for_candidates,
)


def _disk_source_reader(path: str) -> bytes | None:
    """Read *path* from disk, swallowing I/O errors as ``None``.

    The translate-layer's reassign_rust_stable_ids takes a caller-owned
    reader callable so tests can inject in-memory fakes. Production
    callers (this function) pass a disk-backed reader with exception
    handling that matches the reassignment pass's contract: any read
    failure maps to "source unavailable, skip parity rewrite" rather
    than crashing the analyzer.
    """
    try:
        return Path(path).read_bytes()
    except (OSError, ValueError):
        return None


def _repo_anchored_reader(repo_root: Path) -> Callable[[str], bytes | None]:
    """Build a source reader that resolves SCIP ``doc.relative_path`` against
    ``repo_root``, not the process CWD.

    ``rust-analyzer scip`` emits paths relative to the indexed workspace, so the
    reassignment pass hands this reader a repo-relative path like ``src/lib.rs``.
    Read bare, it resolves against ``os.getcwd()``: whenever the survey runs from
    anywhere other than ``repo_root`` (absolute-path surveys, monorepo sub-roots,
    CI runners) the read fails and the stable_id parity reassignment is silently
    skipped, leaving a raw-moniker stable_id where the byte-parity contract
    (ADR-0035) wants the tree-sitter ``rust.py`` anchor. ``pathlib`` leaves an
    already-absolute path unchanged. A successful read is necessary but not
    sufficient for parity: the helper still abstains on rust-analyzer's
    identifier-token span for every multi-line function (INV-dolud).
    (history: WI-kilih)
    """

    def _read(relative_path: str) -> bytes | None:
        return _disk_source_reader(str(repo_root / relative_path))

    return _read


def _emit_user_warning(message: str) -> None:
    """Surface graceful-degrade diagnostics as Python ``UserWarning``.

    :func:`try_analyze_with_rust_analyzer`'s ``log`` defaults to a no-op,
    so without a real log callable every invoke/translate failure
    (including OOM-kills) is swallowed silently. Passing this one makes
    the diagnostics from :mod:`graceful_degrade._format_invocation_failed`
    visible to the user without CLI plumbing. ``stacklevel=3``: a direct
    call from :func:`analyze_rust_with_scip` points the warning at the
    registry dispatch that called the analyzer rather than this helper;
    through the ``run_recording_log`` wrapper it points at the
    graceful-degrade or translate code that logged.
    """
    warnings.warn(message, UserWarning, stacklevel=3)


def _repo_has_rs_files(repo_root: Path) -> bool:
    """Return True iff ``repo_root`` contains at least one ``.rs`` file.

    Used by the engagement check to suppress false-positive warnings on
    repos that simply have no Rust code (where "no SCIP edges" is the
    correct answer, not a silent fall-through). The scan short-circuits
    on first match so cost scales with depth-to-first-Rust-file, not
    total tree size. ``rglob`` swallows :class:`OSError` for unreadable
    subdirectories rather than crashing the analyzer.
    """
    try:
        return next(iter(repo_root.rglob("*.rs")), None) is not None
    except OSError:  # pragma: no cover — pure defensive
        return False


def _has_scip_origin_edge(edges: list[Edge]) -> bool:
    """Return True iff at least one edge carries ``origin='scip'``.

    The artifact-engagement check uses this signature: a successful
    rust-analyzer + SCIP translation produces edges with
    ``origin='scip'``. A SCIP run that completes but produces no usable
    output yields zero such edges even when ``.rs`` files are present —
    a silent engagement failure the caller turns into a warning
    (history: WI-todon).
    """
    return any("scip" in getattr(edge, "origin", []) for edge in edges)


# ADR-0057 §10: a second BACKEND for the language ``rust``, not a language of
# its own — ``rust`` and ``rust_analyzer`` are two producers for one language,
# and the merge anchor says how their records pair: this arm's ``Symbol.name``
# is the SCIP descriptor name as emitted (never ``::``-qualified) and its
# ``Symbol.span`` is the identifier TOKEN rust-analyzer puts in the Definition
# ``range`` (INV-lodum), so the merge pass tests token-inside-item against the
# tree-sitter arm. No authority is declared: on ``kind``, the one attribute
# measured, this arm is the less accurate one (WI-gapup).
# ``executes_analysed_code`` (ADR-0045 §5): indexing runs the analysed crate's
# ``build.rs`` and proc macros, so the opt-in is a per-repository trust grant,
# never a config preference. (history: WI-juzig, WI-hohuh)
@register_analyzer(
    "rust_analyzer",
    priority=45,
    languages=["rust"],
    backend="scip",
    # INV-gabak: the shared SCIP translation stamps this synthetic pass id
    # (ADR-0044, catalog._SYNTHETIC_PASS_IDS) on every record it emits, not
    # this analyzer's registration name. Declared so a consumer joining
    # Edge.origin back to the registry reads a statement, not a coincidence.
    emits_origin="scip",
    executes_analysed_code=True,
    # Nothing to declare: no tracked Symbol attribute has a concrete
    # default, so an unassigned field already reads as an abstention.
    merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_rust_with_scip(repo_root: Path) -> AnalysisResult:
    """Entry point for the SCIP-backed Rust analyzer.

    Returns a skipped result (``BACKEND_DISABLED``) when the opt-in gate
    is False; otherwise
    shells out to ``rust-analyzer scip <repo_root>``, translates the
    emitted SCIP index into hypergumbo ``Symbol`` / ``Edge`` objects
    (through the rust.py stable_id parity helper, which abstains on
    production spans — INV-dolud), and returns them. The fall-through
    conditions (missing binary, non-zero exit, exit-0-with-no-index,
    undecodable blob) are handled inside
    :func:`try_analyze_with_rust_analyzer`, which returns a
    :class:`ScipAttempt`; a failed attempt surfaces here as a skipped
    AnalysisResult carrying the attempt's silence code (WI-luvud), and
    a run that indexed nothing is an empty, unskipped result.

    Engagement diagnostics: a real log callable
    (:func:`_emit_user_warning`) is wired into
    :func:`try_analyze_with_rust_analyzer` so invoke/translate
    failures surface as ``UserWarning`` instead of being swallowed.
    After a successful translate, an artifact-level engagement check
    fires when zero ``origin='scip'`` edges were produced on a repo
    that contains ``.rs`` files — catching a run that completes but
    whose index carries nothing usable.

    The registry calls this with ``repo_root`` being the workspace
    root, which is exactly what ``cargo metadata`` + ``rust-analyzer
    scip`` expect.
    """
    if not should_use_rust_analyzer_backend(repo_root=repo_root):
        # No yes for the SCIP backend, or no working binary. Self-declare the skip so
        # the orchestrator records an honest ``skipped_passes`` entry with this
        # reason rather than the generic "no files matched" (which would be
        # wrong — the repo may well contain .rs files; the backend simply did
        # not run). WI-didil.
        return AnalysisResult(
            skipped=True,
            skip_reason="rust-analyzer backend not enabled",
            skip_reason_code=BACKEND_DISABLED,
        )

    # Mint the run BEFORE dispatching, so its execution_id can be threaded
    # into the translator and every Symbol and Edge this pass emits names a
    # run that is actually serialized. Without a run id the translator
    # fabricates one from a local, never-serialized run to satisfy Edge's
    # WI-higap guard: the output's provenance resolves to nothing, and the
    # pass appears in neither analysis_runs nor limits.skipped_passes.
    # (history: WI-didag)
    run = AnalysisRun.create(  # nosec B106 — pass_id is a pass NAME, not a password;
        # bandit's B106 fires on any ``pass*=`` keyword holding a string literal.
        # Same false positive the analyzer registry already suppresses.
        pass_id="rust_analyzer", version=PASS_VERSION,
    )
    sites: SiteTable = {}
    recorded = run_recording_log(run, _emit_user_warning)
    supplied = take_supplied_index("rust_analyzer", repo_root, run=run, log=recorded)
    result = try_analyze_with_rust_analyzer(
        repo_root, _repo_anchored_reader(repo_root),
        invoke=None if supplied is None else lambda *_args, **_options: supplied,
        # INV-sipod: the translator's refusals land on the run as well.
        log=recorded,
        run_id=run.execution_id,
        sites=sites,
    )
    if result.failed:
        # A missing binary, a non-zero exit, an exit-0-with-no-index and an
        # undecodable blob are different problems with different remedies, so
        # each keeps its own silence code: ``ScipAttempt`` carries the
        # exception taxonomy's distinction through the graceful-degrade
        # boundary instead of collapsing it into one string and one code. See
        # that class for why each state gets the value it does.
        #
        # These are SKIPS, deliberately. ``dependency_unavailable`` and
        # ``pass_crashed`` are skip-host values under ADR-0056, and re-hosting
        # them onto an AnalysisRun is the question ADR-0056 §"What would change
        # this decision" item 5 reserves to the OWNER. (history: WI-luvud)
        return AnalysisResult(
            skipped=True,
            skip_reason=f"rust-analyzer backend: {result.detail}",
            skip_reason_code=result.silence_code,
        )

    symbols, edges = result.symbols, result.edges
    if not _has_scip_origin_edge(edges) and _repo_has_rs_files(repo_root):
        _emit_user_warning(
            f"rust-analyzer backend produced no SCIP-origin edges for "
            f"{repo_root} despite .rs files being present — likely silent "
            f"engagement failure (see WI-todon). Inspect prior warnings for "
            f"invoke-time diagnostics.",
        )
    # WI-luvud: a completed run that indexed nothing is NOT a skip — the
    # backend ran. It says so positively rather than falling through to
    # derive_silence_reason, which would stamp ``no_candidate_files`` ("the
    # pass received zero input files, and no mechanism would change it") on a
    # repository that may be full of .rs. That is the exact false assertion
    # ADR-0056 W3 was built to stop, one pass to the left. Only a pass BODY may
    # report this value, and this body knows: rust-analyzer indexed the
    # workspace and returned nothing to read.
    run.silence_reason = silence_reason_for_candidates(symbols)
    # The run travels WITH the output. collect_analyzer_result appends it to
    # analysis_runs, stamps the productivity counters and the silence reason at
    # the orchestrator chokepoint (INV-gizik / INV-bikaj), and its WI-mosil
    # backstop fills any Symbol the translator left unstamped.
    return AnalysisResult(run=run, symbols=symbols, edges=edges, site_references=sites)
