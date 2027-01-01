# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate for the scip-go backend: on when its program is installed.

Two conditions, both required: nobody turned it off, and the program is there.

"Nobody turned it off" is :func:`hypergumbo_core.backend_selection
.scip_go_enabled`: the ADR-0045 ruling 4 chain, flag > environment > config
tiers, then a default of ON. scip-go runs none of the analysed repository's
code, so ``[backends] scip_go = false`` in the user's ``config.toml`` is an
ordinary preference (ruling 5). The analysed project's ``.hypergumbo.toml``
may not carry it (ruling 3): the index run starts ``go`` with the module as
its directory (``starts_programs_in_project``), so the loader refuses that
file and this tier abstains. The vocabulary and the ordering live in core,
shared with the CLI, so the two cannot disagree about what
``--backend tree-sitter`` means.

"The program is there" is :func:`hypergumbo_core.scip_go_install
.is_scip_go_available`: ``scip-go`` and the ``go`` command it loads packages
through both resolve outside the repository, and ``scip-go --version``
answers. Not installed returns False silently here; the CLI's
``--backend scip-go`` path reports the missing program at exit 2 before a
run starts, and the analyzer records ``dependency_unavailable`` if it
vanishes between the gate and the invocation.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Mapping, Optional

from hypergumbo_core.backend_selection import SCIP_GO_ENV_VAR, scip_go_enabled
from hypergumbo_core.supplied_index import supplied_backends

#: Re-exported so callers and tests import the variable name from here.
ENV_VAR_NAME = SCIP_GO_ENV_VAR


def should_use_scip_go_backend(
    *,
    backend_flag: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    is_available: Optional[Callable[[], bool]] = None,
    repo_root: Optional[Path] = None,
) -> bool:
    """True iff the scip-go backend should run for ``repo_root``."""
    env = environ if environ is not None else os.environ
    if "scip_go" in supplied_backends(repo_root, env):
        return True  # it reads an index given with --scip-index: nothing is launched
    if not scip_go_enabled(flag_choice=backend_flag, environ=env, repo_root=repo_root):
        return False
    if is_available is None:
        from hypergumbo_core.scip_go_install import is_scip_go_available

        return is_scip_go_available(repo_root=repo_root)
    return is_available()
