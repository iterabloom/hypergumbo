# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the scip-go backend.

Registered as ``scip_go``: a second BACKEND for the language ``go``, beside
the tree-sitter ``go`` analyzer (ADR-0057 §10). The registry can see that the
two are producers for one language and how their records pair: this arm's
``Symbol.name`` is the SCIP descriptor name as emitted (``Put``, never
``Store.Put``) and its ``Symbol.span`` is the identifier TOKEN of the
Definition occurrence, so the merge pass tests token-inside-item against the
syntax arm's item span. No measured authority is declared.
``executes_analysed_code`` is False: scip-go type-checks, it does not run
the analysed code, which is why its switch may live in a config file
(ADR-0045 ruling 5). It declares ``starts_programs_in_project``: the index
run starts ``go`` with the module as its directory, so the project's own
``.hypergumbo.toml`` may not carry the key (ruling 3); the user's
``config.toml`` may.

ONE RUN PER MODULE. The repository's modules are the syntax arm's
(:func:`.modules.repository_modules`); each is indexed by itself and the
indexes are joined (:func:`.invoke.index_modules`). The translation reads
the repository's source for one question the index cannot answer
(:func:`.translate.called_outside_members`), through a reader that opens
only files under the repository root.

WHAT A SKIP SAYS. When the gate is False (turned off, or no usable program)
the analyzer returns a skipped result with ``backend_disabled`` and a reason
that says which. When the program is gone at the launch, the skip carries
``dependency_unavailable`` and the warning names the install command; an
index that does not parse is ``pass_crashed``. A completed run that produced
nothing is NOT a skip: the pass ran, and says so. A tree with no ``go.mod``
has nothing this backend can index, which is ``no_candidate_files`` when it
holds no Go file either and ``unreported`` when it does (Go files outside
any module: the run records that line and warns nobody, since nothing is
wrong with the repository). Modules that produced no symbol while Go files
are present are ``unreported`` with a warning.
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
from hypergumbo_core.backend_selection import scip_go_enabled
from hypergumbo_core.ir import PASS_VERSION, AnalysisRun, Edge, Symbol
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    NO_CANDIDATE_FILES,
    PASS_CRASHED,
    UNREPORTED,
    silence_reason_for_candidates,
)
from hypergumbo_core.safety_zones import tmp_artifact_dir
from hypergumbo_core.scip_go_install import scip_go_unavailable_reason
from hypergumbo_core.supplied_index import take_supplied_index
from hypergumbo_lang_mainstream.go import find_go_files

from hypergumbo_lang_scip_go.gate import should_use_scip_go_backend
from hypergumbo_lang_scip_go.invoke import ScipGoNotInstalled, ScipGoRefused, index_modules
from hypergumbo_lang_scip_go.modules import ModuleDir, place_module, repository_modules
from hypergumbo_lang_scip_go.translate import translate_scip_go_to_hg

IndexFn = Callable[..., bytes]
TranslateFn = Callable[..., "tuple[list[Symbol], list[Edge]]"]

_NOT_ENABLED = "scip-go backend not enabled"


def _off_reason(repo_root: Path) -> str:
    """Why the default gate said no: turned off, or on and not available.

    On by default, the backend is skipped on every machine without the
    program. The skip stays ``backend_disabled`` (quiet: the stderr summary
    counts it as routine, as an off backend's), but its reason says which.
    """
    if not scip_go_enabled(repo_root=repo_root):
        return _NOT_ENABLED
    why = scip_go_unavailable_reason(repo_root=repo_root)
    return f"scip-go backend on but not available: {why or 'the probe did not answer'}"


def _emit_user_warning(message: str) -> None:
    warnings.warn(message, UserWarning, stacklevel=3)


def _has_go_files(repo_root: Path) -> bool:
    return next(iter(find_go_files(repo_root)), None) is not None


def source_reader(repo_root: Path) -> Callable[[str], Optional[bytes]]:
    """``relative path -> bytes`` for files under ``repo_root``, else None.

    A path that leaves the root (the index is the indexer's output, not
    ours) or a file that cannot be read answers None.
    """
    root = repo_root.resolve()

    def read(relative: str) -> Optional[bytes]:
        path = (root / relative).resolve()
        if root != path and root not in path.parents:
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    return read


def analyze_go_with_scip_impl(
    repo_root: Path,
    *,
    index: Optional[IndexFn] = None,
    translate: Optional[TranslateFn] = None,
    gate: Optional[Callable[..., bool]] = None,
    log: Optional[Callable[[str], None]] = None,
    modules: Optional[Callable[[Path], List[ModuleDir]]] = None,
) -> AnalysisResult:
    """The body of the registered analyzer, with every collaborator injectable."""
    decide = gate if gate is not None else should_use_scip_go_backend
    if not decide(repo_root=repo_root):
        return AnalysisResult(
            skipped=True,
            skip_reason=_off_reason(repo_root) if gate is None else _NOT_ENABLED,
            skip_reason_code=BACKEND_DISABLED,
        )
    run = AnalysisRun.create(  # nosec B106 - a pass NAME, not a password
        pass_id="scip_go", version=PASS_VERSION,
    )
    emit = log if log is not None else _emit_user_warning
    recorded = run_recording_log(run, emit)
    found = (modules if modules is not None else repository_modules)(repo_root)
    supplied = take_supplied_index("scip_go", repo_root, run=run, log=recorded)
    if supplied is None and not found:
        if _has_go_files(repo_root):
            run_recording_log(run, lambda _message: None)(
                f"scip-go backend indexed nothing in {repo_root}: it holds Go files and no go.mod",
            )
            run.silence_reason = UNREPORTED
        else:
            run.silence_reason = NO_CANDIDATE_FILES
        return AnalysisResult(run=run, symbols=[], edges=[])
    do_index = index if index is not None else index_modules
    do_translate = translate if translate is not None else translate_scip_go_to_hg
    try:
        # The scratch directory is the ``tmp_artifact`` zone's, not a raw
        # ``tempfile.TemporaryDirectory`` outside every zone.
        with tmp_artifact_dir(prefix="hypergumbo-scip-go-") as scratch:
            scip_bytes = (
                do_index(repo_root, found, cwd=Path(scratch), log=recorded) if supplied is None
                # Its paths are the repository's already; its module versions are not yet.
                else place_module(supplied, "", frozenset(module.path for module in found))
            )
        symbols, edges = do_translate(
            scip_bytes, run_id=run.execution_id, read_source=source_reader(repo_root),
            log=recorded,
        )
    except (ScipGoNotInstalled, DecodeError) as exc:
        # The gate found the program; when it is gone now, the warning says
        # how to set it up again.
        missing = isinstance(exc, ScipGoNotInstalled)
        refused = isinstance(exc, ScipGoRefused)
        steps = "\n\nTo set it up:  hypergumbo install-backend scip-go" if missing and not refused else ""
        emit(f"scip-go backend did not run on {repo_root}: {exc}{steps}")
        return AnalysisResult(
            skipped=True,
            skip_reason=f"scip-go backend: {exc}",
            skip_reason_code=DEPENDENCY_UNAVAILABLE if missing else PASS_CRASHED,
        )
    if not symbols and _has_go_files(repo_root):
        emit(
            f"scip-go backend produced no symbols for {repo_root} despite Go files "
            f"in {len(found)} module(s).",
        )
        run.silence_reason = UNREPORTED
    else:
        run.silence_reason = silence_reason_for_candidates(symbols)
    return AnalysisResult(run=run, symbols=symbols, edges=edges)


@register_analyzer(
    "scip_go",
    priority=45,
    languages=["go"],
    backend="scip",
    # The shared SCIP translation stamps this synthetic pass id (ADR-0044) on
    # every record it emits, not this analyzer's registration name. Declared
    # so a consumer joining Edge.origin back to the registry reads a
    # statement, not a coincidence.
    emits_origin="scip",
    executes_analysed_code=False,
    # Its index run starts ``go`` with the module as working directory: the
    # project may not switch it.
    starts_programs_in_project=True,
    # As with the other SCIP arms: nothing to declare, because no tracked
    # attribute's default is a concrete value.
    merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_go_with_scip(repo_root: Path) -> AnalysisResult:
    """Entry point for the SCIP-backed Go analyzer (see the module docstring)."""
    return analyze_go_with_scip_impl(repo_root)
