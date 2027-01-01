# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate for the scip-typescript backend: on by default, when installed.

Two conditions, both required: the backend is on, and the binary is there.

"The backend is on" is :func:`hypergumbo_core.backend_selection
.scip_typescript_enabled` — the ADR-0045 ruling 4 chain, flag > environment >
CONFIG tiers, and then the built-in default, which for this backend is ON
(``SCIP_TYPESCRIPT_DEFAULT``): the compiler executes nothing of the analysed
repository and the probe and launch find no program it supplies. The config
tiers are open to this backend for the reason they are open to scip-python,
so ``[backends] scip_typescript = false`` in ``config.toml`` or
``.hypergumbo.toml`` is an ordinary preference (ruling 5), as is
``HYPERGUMBO_SCIP_TYPESCRIPT=0``.
The vocabulary and the ordering live in core, shared with the CLI, so the
two cannot disagree about what ``--backend tree-sitter`` means.

"The binary is there" is :func:`hypergumbo_core.scip_typescript_install
.is_scip_typescript_available` — the binary and ``node`` found by ``which``
over the ``PATH`` entries outside ``repo_root``, and refused when either
resolves inside it, then a ``--version`` smoke test of the binary, run from
the filesystem root with that ``PATH``.
On but not installed returns False silently here (the analyzer's skip says
why); the CLI's
``--backend scip-typescript`` path reports the missing binary at exit 2
before a run starts, and the analyzer records ``dependency_unavailable`` if
the binary vanishes between the gate and the invocation.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Mapping, Optional

from hypergumbo_core.backend_selection import (
    SCIP_TYPESCRIPT_ENV_VAR,
    scip_typescript_enabled,
)
from hypergumbo_core.supplied_index import supplied_backends

#: Re-exported so callers and tests import the variable name from here.
ENV_VAR_NAME = SCIP_TYPESCRIPT_ENV_VAR


def should_use_scip_typescript_backend(
    *,
    backend_flag: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    is_available: Optional[Callable[[], bool]] = None,
    repo_root: Optional[Path] = None,
) -> bool:
    """True iff the scip-typescript backend should run for ``repo_root``."""
    env = environ if environ is not None else os.environ
    if "scip_typescript" in supplied_backends(repo_root, env):
        return True  # it reads an index given with --scip-index: nothing is launched
    if not scip_typescript_enabled(flag_choice=backend_flag, environ=env, repo_root=repo_root):
        return False
    if is_available is None:
        from hypergumbo_core import scip_typescript_install

        return scip_typescript_install.is_scip_typescript_available(repo_root=repo_root)
    return is_available()
