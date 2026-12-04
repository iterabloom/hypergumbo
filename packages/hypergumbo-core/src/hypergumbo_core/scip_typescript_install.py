# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes for the scip-typescript backend.

scip-typescript (``@sourcegraph/scip-typescript``, an npm package that
drives the TypeScript compiler) is the SCIP producer behind
``hypergumbo-lang-scip-typescript``, the type-checker backend for
TypeScript and JavaScript. Like scip-python it executes NOTHING from the
analysed repository: the compiler reads source files and ``tsconfig.json``
files and infers. So its opt-in is an ordinary preference (ADR-0045 ruling
5, ``[backends] scip_typescript = true``) and not a trust grant.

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
* :func:`is_scip_typescript_integration_installed`: the Python wrapper
  package imports, so ``--backend scip-typescript`` cannot silently do
  nothing.

The pinned version is the one the recorded fixtures were produced with
(ADR-0057 §12). It is also the newest that runs on Node.js 20; later
releases require Node.js 22.
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess  # nosec B404 — used only for its exception types; the probe runs through the safety-zone wrapper
from typing import Any, Callable, Optional

from .safety_zones import repo_inspect_probe

#: The producer binary on ``PATH``.
SCIP_TYPESCRIPT_BINARY = "scip-typescript"
#: The npm package that provides it.
SCIP_TYPESCRIPT_NPM_PACKAGE = "@sourcegraph/scip-typescript"
#: The version the recorded fixtures were produced with.
SCIP_TYPESCRIPT_PINNED_VERSION = "0.4.0"
#: The Python integration package's import name.
SCIP_TYPESCRIPT_INTEGRATION_MODULE = "hypergumbo_lang_scip_typescript"


def is_scip_typescript_available(
    *,
    which: Optional[Callable[[str], Optional[str]]] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> bool:
    """True when the ``scip-typescript`` binary resolves and answers ``--version``."""
    resolve = which if which is not None else shutil.which
    resolved = resolve(SCIP_TYPESCRIPT_BINARY)
    if resolved is None:
        return False
    run = runner if runner is not None else repo_inspect_probe
    try:
        completed = run([resolved, "--version"], capture_output=True, timeout=5.0)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return bool(completed.returncode == 0)


def is_scip_typescript_integration_installed(
    *, find_spec: Optional[Callable[[str], Any]] = None,
) -> bool:
    """True when ``hypergumbo_lang_scip_typescript`` is importable (no import performed)."""
    lookup = find_spec if find_spec is not None else importlib.util.find_spec
    return lookup(SCIP_TYPESCRIPT_INTEGRATION_MODULE) is not None
