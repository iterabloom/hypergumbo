# SPDX-License-Identifier: AGPL-3.0-or-later
"""How every type-checker backend runs: the gate, the run, and what a skip says.

A backend's package says two things in a :class:`BackendArm`: how to get the
index of a repository, and how to translate it. :func:`run_backend` does the
rest, the same way for each of them.

THE GATE (:func:`.backend_selection.backend_runs`). A backend that reads an index given with
``--scip-index`` runs, whatever its switch says, since nothing is launched.
Otherwise it runs when it is on (:func:`.backend_selection.backend_enabled`)
and its program answers outside the analysed repository.

THE RUN. The :class:`~.ir.AnalysisRun` is minted before the index is made, so
every record the translation emits names a run that is in the output. The
index is written to a scratch directory of the ``tmp_artifact`` zone. What the
translation refuses is logged and kept on the run.

WHAT A SKIP SAYS. Each way not to run has its own code, because each has its
own remedy (ADR-0056):

* turned off, or on and not available: ``backend_disabled``, and the reason
  says which. It stays quiet: a backend that is on by default is skipped on
  every machine without its program, and nobody asked for it there.
* the program is gone at the launch, or what the repository needs to be
  indexed is missing: ``dependency_unavailable``, and the warning names the
  install command (not for a program refused because it lies inside the
  repository: installing one the user already has is no remedy).
* the indexer failed, ran out of time, or wrote an index that does not parse:
  ``pass_crashed``. The warning carries the last lines it printed, the cause
  in its own words; the reason in the output keeps the bare message.
* the indexer succeeded and wrote no index: ``unreported``. That is neither a
  crash nor a missing dependency, and the axis has no value for it.

A COMPLETED RUN THAT FOUND NOTHING IS NOT A SKIP: the pass ran, and says so.
With source files it should have read there, that is worth a warning. A
package whose own look at the repository finds nothing to index raises
:class:`NothingToIndex`, and no indexer is started.
"""
from __future__ import annotations

import os
import subprocess  # nosec B404 - its exception types; the launch is a zone wrapper's
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, List, Mapping, Optional, Protocol, Sequence, Tuple

from .analyze.base import AnalysisResult, run_recording_log
from .backend_selection import backend_enabled, backend_runs
from .ir import PASS_VERSION, AnalysisRun, Edge, Symbol
from .memory_headroom import stop_if_indexer_ran_out
from .pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    NO_CANDIDATE_FILES,
    PASS_CRASHED,
    UNREPORTED,
    silence_reason_for_candidates,
)
from .safety_zones import tmp_artifact_dir
from .supplied_index import take_supplied_index
from .tool_output import with_output_tail
from .tool_path import Which, resolve_outside
from .type_backends import TypeBackend, type_backend

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .scip.sites import SiteTable

Log = Callable[[str], None]


class IndexerError(Exception):
    """The index of a repository could not be made.

    ``printed`` is what the indexer wrote, whose end goes in the warning;
    leave it empty when the message already carries the reason.
    """

    silence_code: str = PASS_CRASHED

    def __init__(self, message: str, printed: bytes = b"", *, returncode: Optional[int] = None) -> None:
        super().__init__(message)
        self.printed = printed
        self.returncode = returncode


class IndexerMissing(IndexerError):
    """The indexer, or a program it needs, cannot be found or started."""

    silence_code = DEPENDENCY_UNAVAILABLE


class IndexerRefused(IndexerMissing):
    """The only copy found lies inside the analysed repository; the message says where."""


class NothingToBuild(IndexerError):
    """The indexer needs a build or a project file, and the repository has none."""

    silence_code = DEPENDENCY_UNAVAILABLE


class IndexerFailed(IndexerError):
    """The indexer ran and ended badly, or ran out of time."""


class IndexerWroteNothing(IndexerError):
    """The indexer reported success and left no index."""

    silence_code = UNREPORTED


class NothingToIndex(Exception):
    """The repository holds nothing this backend can index; the message says why."""


class Translate(Protocol):
    """A package's translation of an index into symbols and edges.

    ``sites`` is for it to fill with what the index says at each place a name
    is used; a package that has no use for that ignores it.
    """

    def __call__(
        self, scip_bytes: bytes, repo_root: Path, *, run_id: str, log: Log, sites: "SiteTable",
    ) -> Tuple[List[Symbol], List[Edge]]: ...


@dataclass(frozen=True)
class BackendArm:
    """What a backend's package adds to its description in :mod:`.type_backends`.

    ``index`` makes the index: given the repository, a scratch directory and a
    log, it returns the SCIP bytes or raises one of the errors above.
    ``has_sources`` says whether the built-in analyzer sees files the backend
    should have read. ``place_supplied`` adapts an index somebody else made,
    when ``index`` adapts its own.
    """

    name: str
    index: Callable[[Path, Path, Log], bytes]
    translate: Translate
    has_sources: Callable[[Path], bool]
    place_supplied: Optional[Callable[[bytes, Path], bytes]] = None

    @property
    def description(self) -> TypeBackend:
        return type_backend(self.name)


def _why_not(one: TypeBackend, repo_root: Path) -> str:
    """Why the gate said no: turned off, or on and not available."""
    if not backend_enabled(one.name, repo_root=repo_root):
        return f"{one.program} backend not enabled"
    return f"{one.program} backend on but not available: {one.missing(repo_root)}"


def _warn(message: str) -> None:
    warnings.warn(message, UserWarning, stacklevel=3)


def run_backend(
    arm: BackendArm,
    repo_root: Path,
    *,
    gate: Optional[Callable[[str, Path], bool]] = None,
    log: Optional[Log] = None,
) -> AnalysisResult:
    """Run one backend on ``repo_root`` (the module docstring says how).

    ``gate`` and ``log`` stand in for :func:`.backend_selection.backend_runs`
    and the warnings.
    """
    one = arm.description
    if not (gate if gate is not None else backend_runs)(one.name, repo_root):
        return AnalysisResult(
            skipped=True, skip_reason=_why_not(one, repo_root), skip_reason_code=BACKEND_DISABLED)
    run = AnalysisRun.create(pass_id=one.name, version=PASS_VERSION)  # nosec B106 - a pass NAME, not a password
    emit = log if log is not None else _warn
    recorded = run_recording_log(run, emit)
    sites: "SiteTable" = {}
    # Here and not at the top: the protobuf runtime is needed by a backend
    # that runs, and by nothing else that imports this module.
    from google.protobuf.message import DecodeError

    try:
        supplied = take_supplied_index(one.name, repo_root, run=run, log=recorded)
        if supplied is None:
            with tmp_artifact_dir(prefix=f"hypergumbo-{one.program}-") as scratch:
                scip_bytes = arm.index(repo_root, Path(scratch), recorded)
        else:
            scip_bytes = supplied if arm.place_supplied is None else arm.place_supplied(supplied, repo_root)
        symbols, edges = arm.translate(
            scip_bytes, repo_root, run_id=run.execution_id, log=recorded, sites=sites)
    except NothingToIndex as exc:
        run.silence_reason = NO_CANDIDATE_FILES
        if arm.has_sources(repo_root):
            run_recording_log(run, lambda _message: None)(
                f"{one.program} backend indexed nothing in {repo_root}: {exc}")
            run.silence_reason = UNREPORTED
        return AnalysisResult(run=run, symbols=[], edges=[])
    except (IndexerError, DecodeError) as exc:
        printed, code = (exc.printed, exc.silence_code) if isinstance(exc, IndexerError) else (b"", PASS_CRASHED)
        steps = (
            f"\n\nTo set it up:  hypergumbo install-backend {one.program}"
            if isinstance(exc, IndexerMissing) and not isinstance(exc, IndexerRefused) else ""
        )
        emit(f"{one.program} backend did not run on {repo_root}: {with_output_tail(str(exc), printed)}{steps}")
        return AnalysisResult(
            skipped=True, skip_reason=f"{one.program} backend: {exc}", skip_reason_code=code)
    if not symbols and arm.has_sources(repo_root):
        emit(f"{one.program} backend produced no symbols for {repo_root}, which holds {one.reads} files.")
        run.silence_reason = UNREPORTED
    else:
        run.silence_reason = silence_reason_for_candidates(symbols)
    return AnalysisResult(run=run, symbols=symbols, edges=edges, site_references=sites)


def repository_reader(repo_root: Path) -> Callable[[str], Optional[bytes]]:
    """``relative path -> bytes`` for files under ``repo_root``, else None.

    For a translation that looks at the source. A path that leaves the root
    (the index is the indexer's output, not ours) or a file that cannot be
    read answers None.
    """
    root = repo_root.resolve()

    def read(relative: str) -> Optional[bytes]:
        try:
            path = (root / relative).resolve()
            return path.read_bytes() if root in path.parents else None
        except (OSError, ValueError):
            return None

    return read


def find_program(
    name: str, repo_root: Path, environ: Optional[Mapping[str, str]] = None, *,
    which: Optional[Which] = None, needed_because: str = "",
) -> str:
    """Where ``name`` is outside ``repo_root``, or :class:`IndexerMissing`.

    A copy that lies inside the repository is the repository's to write, so it
    is refused (:class:`IndexerRefused`), never run.
    """
    found, refused = resolve_outside(name, repo_root, os.environ if environ is None else environ, which=which)
    if refused is not None:
        raise IndexerRefused(refused)
    if found is None:
        # No install steps here: this message becomes the skip_reason in the
        # output. The warning has them.
        raise IndexerMissing(f"'{name}' is not on PATH{needed_because}")
    return found


def start_indexer(
    launch: Callable[..., Any], argv: Sequence[str], *,
    what: str, where: Path, timeout_sec: float, **options: Any,
) -> Any:
    """``launch(argv, ...)``, with the ways it can fail to finish as the errors above.

    ``launch`` is the backend's ``analyser_backend`` zone wrapper, so the
    self-proof sees each launch. ``what`` is the command as a person knows it
    (``"scip-go index"``), ``where`` what it was given to read.
    """
    try:
        return launch(list(argv), timeout=timeout_sec, check=False, **options)
    except subprocess.TimeoutExpired as exc:
        printed = exc.stderr or exc.output
        raise IndexerFailed(
            f"{what} timed out after {timeout_sec:.0f}s on {where}",
            printed if isinstance(printed, bytes) else b"",
        ) from exc
    except OSError as exc:
        # Gone since the probe, not executable, a bad interpreter line.
        raise IndexerMissing(f"could not launch '{argv[0]}': {exc}") from exc


def written_index(completed: Any, output: Path, *, what: str, where: Path, hint: str = "") -> bytes:
    """The index a finished indexer wrote to ``output``, or why there is none.

    ``hint`` is what the package could tell from the indexer's own output.
    """
    printed = completed.stderr or b""
    if completed.returncode != 0:
        # A lack of memory is not this backend's failure: it ends the run.
        stop_if_indexer_ran_out(what.split()[0], completed.returncode, printed)
        raise IndexerFailed(
            f"{what} exited {completed.returncode} on {where}{hint}", printed, returncode=completed.returncode)
    if not output.is_file():
        raise IndexerWroteNothing(f"{what} exited 0 but wrote no {output}", printed)
    return output.read_bytes()
