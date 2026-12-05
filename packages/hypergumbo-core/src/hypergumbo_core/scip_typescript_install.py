# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes for the scip-typescript backend.

scip-typescript (``@sourcegraph/scip-typescript``, an npm package that
drives the TypeScript compiler) is the SCIP producer behind
``hypergumbo-lang-scip-typescript``, the type-checker backend for
TypeScript and JavaScript. Like scip-python it executes NOTHING from the
analysed repository: the compiler reads source files and ``tsconfig.json``
files and infers. So it is ON by default when installed, and its switch is
an ordinary preference (ADR-0045 ruling 5, ``[backends] scip_typescript =
false`` or ``HYPERGUMBO_SCIP_TYPESCRIPT=0``), not a trust grant. On by
default, the probe runs on every run that nothing turned the backend off
for, whatever the repository's languages.

That holds for the invocation hypergumbo makes, and the two flags that
would break it are never passed: ``--yarn-workspaces`` and
``--pnpm-workspaces`` launch ``yarn`` and ``pnpm`` in the project (a
repository can commit the yarn it wants run), and ``--infer-tsconfig``
writes a ``tsconfig.json`` into the project directory. The invoker in the
backend package says what is passed instead.

Two probes, the same two the scip-python backend has:

* :func:`is_scip_typescript_available`: the binary resolves on ``PATH`` and
  answers ``--version``, through the ``repo_inspection`` zone's probe
  wrapper. It reads nothing and indexes nothing.
  :func:`scip_typescript_unavailable_reason` says why not.

THE PROBE RUNS NOTHING OF THE ANALYSED REPOSITORY. Run with hypergumbo's own
working directory, which is often inside that repository, ``which`` and the
kernel read a relative ``PATH`` entry (``.``, an empty entry,
``node_modules/.bin``) against it, so ``./scip-typescript`` or the
repository's ``node_modules/.bin/node`` (which the indexer's ``#!/usr/bin/env
node`` line would run) could answer, and a version-manager shim would pick
its program from the repository's version file. So the binary and ``node``
are resolved by :mod:`hypergumbo_core.tool_path` over the absolute ``PATH``
entries outside the repository, refused when they resolve inside it, and the
probe runs from a fresh scratch directory with that ``PATH``. Every other
environment variable passes through, ``NODE_OPTIONS`` and ``NODE_PATH``
among them: they are the user's settings, not the repository's.
* :func:`is_scip_typescript_integration_installed`: the Python wrapper
  package imports, so ``--backend scip-typescript`` cannot silently do
  nothing.

ONE PROBE PER PROCESS. On by default, the backend is asked about twice in
every run (the resolved backend set the results cache keys on, then the
gate), and each ``--version`` starts node. The answer is kept in
``_PROBED`` for the life of the process, keyed on what decides it: the
resolved binary, the resolved ``node`` and the ``PATH`` the probe runs with.
A binary installed or removed mid-process is not seen until the next
process; a different ``PATH`` (or a repository whose entries it drops) is a
new key and a new probe. An injected ``runner`` (tests) is never cached.

The pinned version is the one the recorded fixtures were produced with
(ADR-0057 §12). It is also the newest that runs on Node.js 20; later
releases require Node.js 22.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess  # nosec B404 — used only for its exception types; the probe runs through the safety-zone wrapper
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from . import kept_work
from .safety_zones import repo_inspect_probe, tmp_artifact_dir
from .tool_path import Which, outside_environment, outside_path, resolve_outside

#: The producer binary on ``PATH``.
SCIP_TYPESCRIPT_BINARY = "scip-typescript"
#: The npm package that provides it.
SCIP_TYPESCRIPT_NPM_PACKAGE = "@sourcegraph/scip-typescript"
#: The version the recorded fixtures were produced with.
SCIP_TYPESCRIPT_PINNED_VERSION = "0.4.0"
#: The Python integration package's import name.
SCIP_TYPESCRIPT_INTEGRATION_MODULE = "hypergumbo_lang_scip_typescript"


def scip_typescript_unavailable_reason(
    *,
    repo_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> Optional[str]:
    """``None`` when ``scip-typescript`` resolves and answers ``--version``; else why not.

    The binary, and the ``node`` its ``#!/usr/bin/env node`` line asks for,
    are found by :func:`hypergumbo_core.tool_path.resolve_outside`: over the
    ``PATH`` entries that are absolute and outside ``repo_root``, and refused
    when they resolve inside it. The probe runs from a fresh directory in the
    ``tmp_artifact`` zone, with that ``PATH``, so neither a relative ``PATH``
    entry nor a version-manager shim reading the working directory can let
    the analysed repository choose the program (see the module docstring).
    """
    env = os.environ if environ is None else environ
    binary, refused = resolve_outside(SCIP_TYPESCRIPT_BINARY, repo_root, env, which=which)
    if binary is None:
        return refused or f"'{SCIP_TYPESCRIPT_BINARY}' is not on PATH"
    node, node_refused = resolve_outside("node", repo_root, env, which=which)
    if node_refused is not None:
        return node_refused
    if runner is not None:
        return _version_answer(binary, repo_root, env, runner)
    key = (binary, node or "", outside_path(repo_root, env))
    kept_work.used(scip_typescript_unavailable_reason, key)
    if key not in _PROBED:
        with kept_work.filling(scip_typescript_unavailable_reason, key):
            _PROBED[key] = _version_answer(binary, repo_root, env, repo_inspect_probe)
    return _PROBED[key]


#: ``--version`` answers kept for the process (module docstring, ONE PROBE PER
#: PROCESS): (binary, node, PATH) -> the reason, ``None`` when it answered.
_PROBED: Dict[Tuple[str, str, str], Optional[str]] = {}


def _version_answer(
    binary: str, repo_root: Optional[Path], env: Mapping[str, str], run: Callable[..., Any],
) -> Optional[str]:
    """Run ``binary --version`` from a scratch directory with the outside ``PATH``."""
    try:
        with tmp_artifact_dir(prefix="hypergumbo-scip-typescript-probe-") as neutral:
            completed = run(
                [binary, "--version"], capture_output=True, timeout=5.0,
                cwd=neutral, env=outside_environment(repo_root, env),
            )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return f"'{binary} --version' did not answer: {exc}"
    if completed.returncode != 0:
        return f"'{binary} --version' exited {completed.returncode}"
    return None


def is_scip_typescript_available(
    *,
    repo_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> bool:
    """True when ``scip-typescript`` resolves outside ``repo_root`` and answers ``--version``."""
    return scip_typescript_unavailable_reason(
        repo_root=repo_root, environ=environ, which=which, runner=runner,
    ) is None


def is_scip_typescript_integration_installed(
    *, find_spec: Optional[Callable[[str], Any]] = None,
) -> bool:
    """True when ``hypergumbo_lang_scip_typescript`` is importable (no import performed)."""
    lookup = find_spec if find_spec is not None else importlib.util.find_spec
    return lookup(SCIP_TYPESCRIPT_INTEGRATION_MODULE) is not None
