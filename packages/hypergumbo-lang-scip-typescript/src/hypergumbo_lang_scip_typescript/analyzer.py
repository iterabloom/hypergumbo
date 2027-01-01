# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the scip-typescript backend.

Registered as ``scip_typescript``: a second BACKEND for the languages
``typescript`` and ``javascript``, beside the tree-sitter ``javascript``
analyzer (ADR-0057 §10). Its ``Symbol.name`` is the declaration's own name
(``area``, never ``Shape.area``) and its ``Symbol.span`` is the identifier
TOKEN of the Definition occurrence, so the merge pass tests
token-inside-item against the syntax arm's item span. No measured authority
is declared, and ``executes_analysed_code`` is False: the TypeScript compiler
infers, it does not run the analysed code, which is why it is on by default
and its switch may live in a config file (ADR-0045 ruling 5).

WHAT IS INDEXED. Two steps (:mod:`.invoke` says why): the repository's own
projects, then a project of hypergumbo's own, written in the scratch
directory, for the files of the syntax arm that no project's index holds.
The two indexes are one byte string to the translation. A file the indexer
skips (it skips files over one megabyte) is in neither.

The backend is ON by default (``backend_selection.SCIP_TYPESCRIPT_DEFAULT``)
and runs when the binary is installed. When the gate is False (turned off,
or on with no usable binary) the analyzer returns a skipped result with
``backend_disabled``, so the orchestrator records an honest, quiet
``skipped_passes`` entry whose reason says which. When the binary passed the
gate and then could not be run (gone since the probe, or refused because it
resolves inside the repository) the skip carries ``dependency_unavailable``.
A project that could not be indexed is reported
as a warning and recorded on the run, and the rest of the repository is
still indexed. A completed run that produced nothing is NOT a skip: the pass
ran, and says so, as ``unreported`` when the tree holds TypeScript or
JavaScript, since an empty index of such a tree says the indexer saw no
files, not that the files held nothing.

WHAT THIS ARM DOES NOT DO. It reads no Vue or Svelte file (the compiler does
not). A call made in top-level code, or inside a function the index gives no
symbol (an anonymous callback), is credited to the innermost declaration the
index does model, or to none: the shared ingest's rule. A reference inside a
class member the index gives no extent (a field's type or initializer, a
class-field arrow, an accessor's body) is credited to none, not to the
class. A reference to a library or a dependency is not an edge.

WHAT IT HANDS OVER BESIDES RECORDS. The site table
(``AnalysisResult.site_references``): what the index references at each
token. The site-resolution linker answers the syntax arm's unresolved calls
from it, at the callee token each call records, with the syntax arm's
caller.
"""
from __future__ import annotations

import warnings
from pathlib import Path
from typing import Callable, List, Optional

from google.protobuf.message import DecodeError

from hypergumbo_core.analyze.base import AnalysisResult, run_recording_log
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    as_emitted,
    register_analyzer,
)
from hypergumbo_core.backend_selection import scip_typescript_enabled
from hypergumbo_core.scip_typescript_install import scip_typescript_unavailable_reason
from hypergumbo_core.ir import PASS_VERSION, AnalysisRun, Edge, Symbol
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    PASS_CRASHED,
    UNREPORTED,
    silence_reason_for_candidates,
)
from hypergumbo_core.safety_zones import tmp_artifact_dir
from hypergumbo_core.scip.sites import SiteTable
from hypergumbo_core.supplied_index import take_supplied_index
from hypergumbo_lang_mainstream.js_ts import find_js_ts_files

from hypergumbo_lang_scip_typescript.gate import should_use_scip_typescript_backend
from hypergumbo_lang_scip_typescript.invoke import (
    ScipTypescriptNotInstalled,
    ScipTypescriptRefused,
    index_projects,
    repository_projects,
    write_rest_project,
)
from hypergumbo_lang_scip_typescript.translate import (
    indexed_paths,
    translate_scip_typescript_to_hg,
)

IndexFn = Callable[..., bytes]
TranslateFn = Callable[..., "tuple[list[Symbol], list[Edge]]"]


_NOT_ENABLED = "scip-typescript backend not enabled"


def _off_reason(repo_root: Path) -> str:
    """Why the default gate said no: turned off, or on and not available.

    On by default, the backend is skipped on every machine without the
    binary. The skip stays ``backend_disabled`` (quiet: the stderr summary
    counts it as routine, as an off backend's), but its reason says which.
    """
    if not scip_typescript_enabled(repo_root=repo_root):
        return _NOT_ENABLED
    why = scip_typescript_unavailable_reason(repo_root=repo_root)
    return f"scip-typescript backend on but not available: {why or 'the probe did not answer'}"


def _emit_user_warning(message: str) -> None:
    warnings.warn(message, UserWarning, stacklevel=3)


def _source_files(repo_root: Path) -> List[Path]:
    """The syntax arm's TypeScript and JavaScript files, resolved."""
    return sorted(path.resolve() for path in find_js_ts_files(repo_root))


def index_repository(
    repo_root: Path, scratch: Path, *,
    log: Callable[[str], None],
    index: Optional[IndexFn] = None,
) -> bytes:
    """The SCIP bytes for ``repo_root``: its projects, then the files they left out."""
    do_index = index if index is not None else index_projects
    root = repo_root.resolve()
    scip_bytes = do_index(repo_root, repository_projects(repo_root), cwd=scratch, log=log)
    covered = indexed_paths(scip_bytes)
    rest = [
        path for path in _source_files(repo_root)
        if path.relative_to(root).as_posix() not in covered
    ]
    if rest:
        project = write_rest_project(scratch / "rest", rest)
        scip_bytes += do_index(repo_root, [project], cwd=scratch, log=log)
    return scip_bytes


def analyze_typescript_with_scip_impl(
    repo_root: Path,
    *,
    index: Optional[IndexFn] = None,
    translate: Optional[TranslateFn] = None,
    gate: Optional[Callable[..., bool]] = None,
    log: Optional[Callable[[str], None]] = None,
) -> AnalysisResult:
    """The body of the registered analyzer, with every collaborator injectable."""
    decide = gate if gate is not None else should_use_scip_typescript_backend
    if not decide(repo_root=repo_root):
        return AnalysisResult(
            skipped=True,
            skip_reason=_off_reason(repo_root) if gate is None else _NOT_ENABLED,
            skip_reason_code=BACKEND_DISABLED,
        )
    run = AnalysisRun.create(  # nosec B106 — a pass NAME, not a password
        pass_id="scip_typescript", version=PASS_VERSION,
    )
    do_translate = translate if translate is not None else translate_scip_typescript_to_hg
    emit = log if log is not None else _emit_user_warning
    recorded = run_recording_log(run, emit)
    try:
        # The scratch directory is the ``tmp_artifact`` zone's, not a raw
        # ``tempfile.TemporaryDirectory`` outside every zone.
        with tmp_artifact_dir(prefix="hypergumbo-scip-typescript-") as scratch:
            scip_bytes = take_supplied_index("scip_typescript", repo_root, run=run, log=recorded)
            if scip_bytes is None:
                scip_bytes = index_repository(repo_root, Path(scratch), log=recorded, index=index)
        sites: SiteTable = {}
        symbols, edges = do_translate(
            scip_bytes, run_id=run.execution_id, log=recorded, repo_root=repo_root,
            sites=sites,
        )
    except (ScipTypescriptNotInstalled, DecodeError) as exc:
        # The gate found the binary; when it is gone now, the warning says
        # how to set it up again.
        missing = isinstance(exc, ScipTypescriptNotInstalled)
        refused = isinstance(exc, ScipTypescriptRefused)
        steps = "\n\nTo set it up:  hypergumbo install-backend scip-typescript" if missing and not refused else ""
        emit(f"scip-typescript backend did not run on {repo_root}: {exc}{steps}")
        return AnalysisResult(
            skipped=True,
            skip_reason=f"scip-typescript backend: {exc}",
            skip_reason_code=DEPENDENCY_UNAVAILABLE if missing else PASS_CRASHED,
        )
    if not symbols and _source_files(repo_root):
        emit(
            f"scip-typescript backend produced no symbols for {repo_root} despite "
            f"TypeScript or JavaScript files being present.",
        )
        run.silence_reason = UNREPORTED
    else:
        run.silence_reason = silence_reason_for_candidates(symbols)
    return AnalysisResult(run=run, symbols=symbols, edges=edges, site_references=sites)


@register_analyzer(
    "scip_typescript",
    priority=45,
    languages=["typescript", "javascript"],
    backend="scip",
    # The shared SCIP translation stamps this synthetic pass id (ADR-0044) on
    # every record it emits, not this analyzer's registration name. Declared
    # so a consumer joining Edge.origin back to the registry reads a
    # statement, not a coincidence.
    emits_origin="scip",
    executes_analysed_code=False,
    # As with the other SCIP arms: nothing to declare, because no tracked
    # attribute's default is a concrete value.
    merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_typescript_with_scip(repo_root: Path) -> AnalysisResult:
    """Entry point for the SCIP-backed TypeScript and JavaScript analyzer."""
    return analyze_typescript_with_scip_impl(repo_root)
