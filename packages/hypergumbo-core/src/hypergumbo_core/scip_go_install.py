# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes for the scip-go backend.

scip-go (``github.com/scip-code/scip-go``, a Go program built on the Go
toolchain's own package loader and type checker) is the SCIP producer behind
``hypergumbo-lang-scip-go``, the type-checker backend for Go. It executes
NOTHING from the analysed repository: it asks ``go list`` which packages the
module has, reads the Go files and type-checks them. So it is ON by default
when installed, and its switch is an ordinary preference (ADR-0045 ruling 5,
``[backends] scip_go = false`` in the user's config or
``HYPERGUMBO_SCIP_GO=0``), not a trust grant. On by default, the probe runs on
every run that nothing turned the backend off for, whatever the repository's
languages.

IT NEEDS TWO PROGRAMS. ``scip-go`` starts ``go`` each time it indexes, so a
machine with the one and not the other cannot run the backend, and
:func:`scip_go_unavailable_reason` says which is missing. Go must be 1.26 or
newer to build and run the pinned release. The probe does not ask ``go`` for
its version: an older one fails the index run, which says so itself.

THE PROBE RUNS NOTHING OF THE ANALYSED REPOSITORY. Both programs are resolved
by :func:`hypergumbo_core.tool_path.resolve_outside`: over the ``PATH`` entries
that are absolute and outside the repository, then ``install-backend``'s own
``bin``, refused when they resolve inside the repository. ``scip-go --version``
then runs from the filesystem root with that ``PATH``
(:func:`hypergumbo_core.tool_probe.version_answer`, the run every
backend's probe shares), through the ``repo_inspection`` zone's probe wrapper.
It reads nothing and indexes nothing. ``go`` is looked up and not started.

:func:`is_scip_go_integration_installed` is the other half: the Python wrapper
package imports, so ``--backend scip-go`` cannot silently do nothing.

ONE PROBE PER PROCESS. On by default, the backend is asked about twice in
every run (the resolved backend set the results cache keys on, then the gate).
The answer is kept in ``_PROBED`` for the life of the process, keyed on what
decides it: the resolved binary, the resolved ``go`` and the ``PATH`` the probe
runs with. Both programs are looked up on every call, so one installed or
removed mid-process is seen; a ``scip-go`` replaced at the same path is not
probed again until the next process. A different ``PATH`` (or a repository whose
entries it drops) is a new key and a new probe. An injected ``runner`` (tests)
is never cached.

The pinned version is the one ``install-backend`` builds, from the modules
whose hashes are in ``backend_locks/scip-go-0.2.10.sum``.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from . import kept_work
from .safety_zones import repo_inspect_probe
from .tool_path import Which, outside_path, resolve_outside
from .tool_probe import version_answer

#: The producer binary on ``PATH``.
SCIP_GO_BINARY = "scip-go"
#: The Go module that provides it; its command is the package ``cmd/scip-go``.
SCIP_GO_MODULE = "github.com/scip-code/scip-go"
#: The release ``install-backend`` builds (the module version is ``v`` + this).
SCIP_GO_PINNED_VERSION = "0.2.10"
#: The Python integration package's import name.
SCIP_GO_INTEGRATION_MODULE = "hypergumbo_lang_scip_go"


def scip_go_unavailable_reason(
    *,
    repo_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> Optional[str]:
    """``None`` when ``scip-go`` and ``go`` resolve and ``scip-go`` answers ``--version``; else why not.

    Both are found over the ``PATH`` entries that are absolute and outside
    ``repo_root``, and refused when they resolve inside it (see the module
    docstring).
    """
    env = os.environ if environ is None else environ
    binary, refused = resolve_outside(SCIP_GO_BINARY, repo_root, env, which=which)
    if binary is None:
        return refused or f"'{SCIP_GO_BINARY}' is not on PATH"
    go, go_refused = resolve_outside("go", repo_root, env, which=which)
    if go is None:
        return go_refused or f"'go' is not on PATH, and {SCIP_GO_BINARY} needs the Go toolchain"
    if runner is not None:
        return version_answer(binary, repo_root, env, runner, timeout=5.0)
    key = (binary, go, outside_path(repo_root, env))
    kept_work.used(scip_go_unavailable_reason, key)
    if key not in _PROBED:
        with kept_work.filling(scip_go_unavailable_reason, key):
            _PROBED[key] = version_answer(binary, repo_root, env, repo_inspect_probe, timeout=5.0)
    return _PROBED[key]


#: ``--version`` answers kept for the process (module docstring, ONE PROBE PER
#: PROCESS): (binary, go, PATH) -> the reason, ``None`` when it answered.
_PROBED: Dict[Tuple[str, str, str], Optional[str]] = {}


def is_scip_go_available(
    *,
    repo_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> bool:
    """True when ``scip-go`` and ``go`` resolve outside ``repo_root`` and ``scip-go`` answers ``--version``."""
    return scip_go_unavailable_reason(
        repo_root=repo_root, environ=environ, which=which, runner=runner,
    ) is None


def is_scip_go_integration_installed(
    *, find_spec: Optional[Callable[[str], Any]] = None,
) -> bool:
    """True when ``hypergumbo_lang_scip_go`` is importable (no import performed)."""
    lookup = find_spec if find_spec is not None else importlib.util.find_spec
    return lookup(SCIP_GO_INTEGRATION_MODULE) is not None
