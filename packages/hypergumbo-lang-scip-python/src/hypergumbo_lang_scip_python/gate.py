# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate for the scip-python backend: on when its binary is installed.

Two conditions, both required: nobody turned it off, and the binary is there.

"Nobody turned it off" is :func:`hypergumbo_core.backend_selection
.scip_python_enabled` — the ADR-0045 ruling 4 chain, flag > environment >
CONFIG tiers, then a default of ON. The config tiers are the tier the Rust
backend cannot have: enabling rust-analyzer executes the analysed crate's
``build.rs``, so its durable opt-in is a per-repository trust grant;
pyright executes nothing, so ``[backends] scip_python = false`` in the
user's ``config.toml`` is an ordinary preference (ruling 5). The analysed
project's ``.hypergumbo.toml`` may not carry it (ruling 3): scip-python
starts pip and python with the project as working directory
(``starts_programs_in_project``), so the loader refuses that file and this
tier abstains.
The vocabulary and the ordering live in core, shared with the CLI, so the
two cannot disagree about what ``--backend tree-sitter`` means.

"The binary is there" is :func:`hypergumbo_core.scip_python_install
.is_scip_python_available` — ``which`` plus a ``--version`` smoke test.
Not installed returns False silently here; the CLI's
``--backend scip-python`` path reports the missing binary at exit 2 before
a run starts, and the analyzer records ``dependency_unavailable`` if the
binary vanishes between the gate and the invocation.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Mapping, Optional

from hypergumbo_core.backend_selection import (
    SCIP_PYTHON_ENV_VAR,
    scip_python_enabled,
)
from hypergumbo_core.supplied_index import supplied_backends

#: Re-exported so callers and tests import the variable name from here.
ENV_VAR_NAME = SCIP_PYTHON_ENV_VAR


def should_use_scip_python_backend(
    *,
    backend_flag: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    is_available: Optional[Callable[[], bool]] = None,
    repo_root: Optional[Path] = None,
) -> bool:
    """True iff the scip-python backend should run for ``repo_root``."""
    env = environ if environ is not None else os.environ
    if "scip_python" in supplied_backends(repo_root, env):
        return True  # it reads an index given with --scip-index: nothing is launched
    if not scip_python_enabled(flag_choice=backend_flag, environ=env, repo_root=repo_root):
        return False
    if is_available is None:
        from hypergumbo_core.scip_python_install import is_scip_python_available

        return is_scip_python_available(repo_root=repo_root)
    return is_available()
