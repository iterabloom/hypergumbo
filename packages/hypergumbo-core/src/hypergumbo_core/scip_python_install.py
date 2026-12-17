# SPDX-License-Identifier: AGPL-3.0-or-later
"""Availability probes for the scip-python backend (WI-nanom).

scip-python (``@sourcegraph/scip-python``, an npm package bundling pyright)
is the SCIP producer behind ``hypergumbo-lang-scip-python``, the second
such backend and the first that executes NOTHING from the analysed
repository: pyright performs static inference only. The Rust backend's
trust-store gate therefore does not apply: it is on once installed, and
turning it off is an ordinary preference (ADR-0045 rulings 5 and 9,
``[backends] scip_python = false``).

Two probes, mirroring :mod:`rust_analyzer_install`:

* :func:`is_scip_python_available` — the ``scip-python`` binary resolves
  outside the repository (``PATH``, then hypergumbo's own ``bin``) and
  answers ``--version`` (a rustup-proxy-shaped failure is the
  reason a bare ``which`` is not enough). Through the ``repo_inspection``
  safety zone's probe wrapper: it reads nothing and indexes nothing.
* :func:`is_scip_python_integration_installed` — the Python wrapper package
  imports, so ``--backend scip-python`` cannot silently no-op the way the
  Rust backend once did (BUG-06).

``hypergumbo install-backend scip-python`` installs the program and the
package (:mod:`backend_install`), the program in hypergumbo's own folder. On
a machine it has no download for, it prints copy-paste steps instead, worked
out for the machine by :mod:`install_steps` (Node.js when npm is absent, a
no-root ``--prefix`` install, the ``PATH`` lines when ``~/.local/bin`` is not
on it). The pinned version is the one every recorded fixture was produced
with (ADR-0057 §12).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .tool_path import Which
from .tool_probe import unavailable_reason

#: The producer binary on ``PATH``.
SCIP_PYTHON_BINARY = "scip-python"
#: The npm package that provides it.
SCIP_PYTHON_NPM_PACKAGE = "@sourcegraph/scip-python"
#: The version the recorded fixtures were produced with.
SCIP_PYTHON_PINNED_VERSION = "0.6.6"
#: The Python integration package's import name.
SCIP_PYTHON_INTEGRATION_MODULE = "hypergumbo_lang_scip_python"


def is_scip_python_available(
    *,
    repo_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> bool:
    """True when the ``scip-python`` binary resolves outside ``repo_root`` and answers ``--version``."""
    return unavailable_reason(
        SCIP_PYTHON_BINARY, timeout=5.0, repo_root=repo_root, environ=environ,
        which=which, runner=runner,
    ) is None


def is_scip_python_integration_installed(
    *, find_spec: Optional[Callable[[str], Any]] = None,
) -> bool:
    """True when ``hypergumbo_lang_scip_python`` is importable (no import performed)."""
    lookup = find_spec if find_spec is not None else importlib.util.find_spec
    return lookup(SCIP_PYTHON_INTEGRATION_MODULE) is not None
