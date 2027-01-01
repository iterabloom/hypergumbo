# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shell-out wrapper for ``scip-go index``, one run per module.

``scip-go index --module-root <module> --module-version 0 --output FILE
./...`` loads every package of one Go module through the Go toolchain's own
package loader (``go list``), type-checks them, and writes one SCIP index.
It reads source and ``go.mod`` files and runs none of the repository's code,
which is why this backend is on by default and its switch is a preference,
not a trust grant.

WHAT THE TOOLCHAIN IS TOLD (:func:`go_environment`). scip-go starts ``go``
with the module as its directory, and ``go`` reads the module's ``go.mod``,
so the environment fixes everything a ``go.mod`` or the user's Go settings
could otherwise turn into a download, a compiler run, or a write:

* ``GOPROXY=off``, ``GOSUMDB=off``, ``GONOPROXY=none`` and ``GOVCS=*:off``:
  no module is downloaded. The last two close the way around the first: a
  ``GOPRIVATE`` or ``GONOPROXY`` of the user's names modules that Go fetches
  straight from their version-control host whatever ``GOPROXY`` says, and
  ``GONOPROXY=none`` names no module, while ``GOVCS=*:off`` forbids every
  version-control program for such a fetch. A dependency that is not in the
  user's module cache (or the module's ``vendor`` directory) is not loaded; the calls into it stay as the syntax arm left
  them, and everything the module itself and the standard library declare
  is still typed. ``go mod download`` in the module, run by the user, fills
  the cache.
* ``GOTOOLCHAIN=local``: a ``go`` or ``toolchain`` line asking for another
  Go version downloads none.
* ``CGO_ENABLED=0``: no C compiler and no ``pkg-config`` is started on the
  repository's files. A file that imports ``"C"`` is left out of the index.
* ``GOFLAGS=-buildvcs=false``, replacing the user's ``GOFLAGS``: no
  version-control program is started in the repository, and a ``-mod=mod``
  or ``-toolexec`` of the user's does not reach this run. With no ``-mod``
  flag Go reads ``go.mod`` without rewriting it and uses a ``vendor``
  directory where the module has one.
* ``GOWORK=off``: a ``go.work`` is not read, so its ``go.work.sum`` is never
  rewritten. Modules of one tree that reach each other only through a
  workspace are indexed apart; the translation still joins their symbols
  (:mod:`.modules`).
* ``GOCACHE`` under hypergumbo's own cache directory
  (:func:`build_cache_directory`): the loader compiles the standard library
  and the module's dependencies for their type information on the first
  run (about 110 MB and ten seconds), and reuses it afterwards. Nothing
  goes to the user's own Go build cache.

WHAT RUNS, AND WHERE. The process runs in the caller's scratch directory,
never the repository: scip-go asks ``git`` about its working directory, and
there it finds no repository. The binary and ``go`` are found over the
``PATH`` entries that are absolute and outside the repository, then in
``install-backend``'s own ``bin`` (:mod:`hypergumbo_core.tool_path`); the
child gets that ``PATH`` too. One that resolves inside the repository is
refused (:class:`ScipGoRefused`). The index is written to the scratch
directory; nothing is written into the repository.

ONE MODULE, ONE RUN (:func:`index_modules`). A module that cannot be loaded
(a ``go.mod`` this Go is too old for, a ``go.mod`` that does not parse) fails
its own run and no other, and scip-go says why in one line
(:func:`stated_reason`). The runs that succeed are joined; the ones that fail
are reported in one line. A module with no package gives an empty index, and
one whose source does not compile gives an index of what did: neither is a
failure. A missing binary is not caught there, since no other run would find
it either. The runs of one repository share :data:`RUN_BUDGET_SEC`: once it
is used up, the modules not yet started are left out and named in one line.

``which`` and ``runner`` are injectable so tests never touch ``PATH`` or
shell out.
"""
from __future__ import annotations

import os
import subprocess  # nosec B404 - required for the scip-go invocation
import time
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional, Sequence

from hypergumbo_core.memory_headroom import stop_if_indexer_ran_out
from hypergumbo_core.safety_zones import backend_index_scip_go, cache_mkdir, user_cache_root
from hypergumbo_core.scip_go_install import SCIP_GO_BINARY
from hypergumbo_core.tool_output import with_output_tail
from hypergumbo_core.tool_path import Which, outside_environment, resolve_outside

from hypergumbo_lang_scip_go.modules import TREE_VERSION, ModuleDir, place_module

#: How long the runs of one repository may take together before the modules
#: not yet started are left out (a tree of forty example modules, each with
#: its own dependencies to type-check).
RUN_BUDGET_SEC = 1800.0

#: What ``go`` is told for every run (module docstring, WHAT THE TOOLCHAIN IS
#: TOLD). ``GOCACHE`` is added per run.
GO_SETTINGS = {
    "GOPROXY": "off",
    "GOSUMDB": "off",
    "GONOPROXY": "none",
    "GOVCS": "*:off",
    "GOTOOLCHAIN": "local",
    "CGO_ENABLED": "0",
    "GOFLAGS": "-buildvcs=false",
    "GOWORK": "off",
}


class ScipGoError(Exception):
    """Base class for :func:`run_scip_go_index` failures."""


class ScipGoNotInstalled(ScipGoError):
    """The ``scip-go`` binary, or the ``go`` it needs, is not resolvable."""


class ScipGoRefused(ScipGoNotInstalled):
    """The binary, or ``go``, resolves inside the analysed repository."""


class ScipGoInvocationFailed(ScipGoError):
    """The binary ran but exited non-zero or timed out; carries stderr and the exit code."""

    def __init__(self, message: str, stderr: bytes, *, returncode: Optional[int] = None) -> None:
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode


class ScipGoNoOutput(ScipGoError):
    """The invocation exited 0 but wrote no index."""

    def __init__(self, message: str, stderr: bytes) -> None:
        super().__init__(message)
        self.stderr = stderr


def stated_reason(stderr: bytes) -> str:
    """The line in which scip-go says why it stopped, or ``""``.

    It writes ``error: ...`` for a failure it handled (``go`` refused the
    module) and a Go ``panic: ...`` followed by a stack trace for one it did
    not (a ``go.mod`` that does not parse). The first such line is the
    reason; the end of the output, which a caller would otherwise show, is
    the bottom of the stack trace.
    """
    for line in stderr.decode("utf-8", "replace").splitlines():
        if line.startswith(("error:", "panic:")):
            return line.strip()[:400]
    return ""


def build_cache_directory(scratch: Path) -> Path:
    """Where ``go`` keeps what it compiles: ``go-build`` under hypergumbo's
    cache directory, or under ``scratch`` when that cannot be created."""
    kept = user_cache_root() / "go-build"
    try:
        cache_mkdir(kept, parents=True, exist_ok=True)
    except OSError:
        return scratch / "go-build"
    return kept


def go_environment(environ: Mapping[str, str], build_cache: Path) -> "dict[str, str]":
    """``environ`` with the settings of :data:`GO_SETTINGS` and the build cache."""
    child = dict(environ)
    child.update(GO_SETTINGS)
    child["GOCACHE"] = str(build_cache)
    return child


def run_scip_go_index(
    repo_root: Path,
    module_root: Path,
    *,
    cwd: Path,
    output_name: str = "index.scip",
    scip_go_bin: str = SCIP_GO_BINARY,
    timeout_sec: float = 900.0,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> bytes:
    """Run ``scip-go index`` on the module at ``module_root`` and return the SCIP bytes.

    ``cwd`` is a caller-owned scratch directory: the process runs there and
    the index is written there. The timeout defaults to 15 minutes.
    """
    env = os.environ if environ is None else environ
    resolved, refused = resolve_outside(scip_go_bin, repo_root, env, which=which)
    if refused is not None:
        raise ScipGoRefused(refused)
    if resolved is None:
        # The install steps live in the analyzer's warning, not here: this
        # message becomes the pass's skip_reason in the emitted map.
        raise ScipGoNotInstalled(f"'{scip_go_bin}' is not on PATH")
    go, go_refused = resolve_outside("go", repo_root, env, which=which)
    if go_refused is not None:
        raise ScipGoRefused(go_refused)
    if go is None:
        raise ScipGoNotInstalled("'go' is not on PATH, and scip-go loads packages through it")
    output = cwd / output_name
    argv = [
        resolved, "index",
        "--module-root", str(module_root.resolve()),
        "--module-version", TREE_VERSION,
        "--output", str(output),
        "./...",
    ]
    # The default launcher is the declared ``analyser_backend`` zone wrapper,
    # so the self-proof sees the launch; ``runner`` stays the test seam.
    run = runner if runner is not None else backend_index_scip_go
    try:
        completed = run(  # nosec B603 - argv is built here from a resolved binary
            argv, cwd=str(cwd), capture_output=True, timeout=timeout_sec, check=False,
            env=go_environment(outside_environment(repo_root, env), build_cache_directory(cwd)),
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr if isinstance(exc.stderr, bytes) else b""
        raise ScipGoInvocationFailed(
            f"scip-go index timed out after {timeout_sec:.0f}s on {module_root}", stderr,
        ) from exc
    except OSError as exc:
        # Gone since the probe, or not executable: the backend is skipped
        # with this reason, not a traceback.
        raise ScipGoNotInstalled(f"could not launch '{resolved}': {exc}") from exc
    stderr = completed.stderr or b""
    if completed.returncode != 0:
        stop_if_indexer_ran_out("scip-go", completed.returncode, stderr)
        said = stated_reason(stderr)
        raise ScipGoInvocationFailed(
            f"scip-go index exited {completed.returncode} on {module_root}"
            + (f": {said}" if said else ""),
            b"" if said else stderr, returncode=completed.returncode,
        )
    if not output.is_file():
        raise ScipGoNoOutput(f"scip-go index exited 0 but wrote no {output}", stderr)
    return output.read_bytes()


def _listed(names: Sequence[str]) -> str:
    """The first five of ``names``, and how many more there are."""
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def index_modules(
    repo_root: Path,
    modules: Sequence[ModuleDir],
    *,
    cwd: Path,
    log: Callable[[str], None],
    invoke: Optional[Callable[..., bytes]] = None,
    budget_sec: float = RUN_BUDGET_SEC,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """The joined index of ``modules``: one run each, the failures left out.

    Returns the concatenated bytes of the runs that produced an index, each
    placed in the repository (:func:`.modules.place_module`); empty when none
    did. The modules that failed are reported through ``log`` in one line,
    with the first failure's reason, and so are the ones not started because
    the runs before them used up ``budget_sec``.
    """
    do_invoke = invoke if invoke is not None else run_scip_go_index
    tree_modules = frozenset(module.path for module in modules)
    parts: List[bytes] = []
    failed: List[str] = []
    not_started: List[str] = []
    first_reason = ""
    started = clock()
    for number, module in enumerate(modules):
        if clock() - started >= budget_sec:
            not_started.append(module.relative or ".")
            continue
        try:
            raw = do_invoke(repo_root, module.directory, cwd=cwd, output_name=f"index-{number}.scip")
        except (ScipGoInvocationFailed, ScipGoNoOutput) as exc:
            failed.append(module.relative or ".")
            if not first_reason:
                first_reason = with_output_tail(str(exc), exc.stderr)
            continue
        parts.append(place_module(raw, module.relative, tree_modules))
    if failed:
        log(f"scip-go could not index {len(failed)} of {len(modules)} module(s) "
            f"({_listed(failed)}): {first_reason}")
    if not_started:
        log(f"scip-go did not index {len(not_started)} of {len(modules)} module(s) "
            f"({_listed(not_started)}): the earlier modules used the {budget_sec:.0f}s "
            f"this backend gives one repository")
    return b"".join(parts)
