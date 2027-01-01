# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opt-in gate for the scip-java backend.

Two conditions, both required: the user asked, and the launcher is there.

"The user asked" is :func:`hypergumbo_core.backend_selection
.resolve_scip_java_optin` — the ADR-0045 ruling 4 chain, flag > environment
> the per-repository TRUST grant. No config tier: indexing runs the
repository's Maven or Gradle build, which executes its build scripts, so a
``[backends] scip_java`` line in a config file is refused (ruling 2) and a
``.hypergumbo.toml`` committed in the analysed repository can never turn it
on. ``hypergumbo trust-backend scip-java <repo>`` is the durable opt-in, and
a change to a build file revokes it (:mod:`hypergumbo_core.backend_trust`).

"The launcher is there" is :func:`hypergumbo_core.scip_java_install
.is_scip_java_available` — ``which`` plus a ``--version`` smoke test. Opted
in but not installed returns False silently here; the CLI's ``--backend
scip-java`` path reports the missing launcher at exit 2 before a run starts,
and the analyzer records ``dependency_unavailable`` if the launcher vanishes
between the gate and the invocation.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Mapping, Optional

from hypergumbo_core.backend_selection import SCIP_JAVA_ENV_VAR, resolve_scip_java_optin
from hypergumbo_core.supplied_index import supplied_backends

#: Re-exported so callers and tests import the variable name from here.
ENV_VAR_NAME = SCIP_JAVA_ENV_VAR


def should_use_scip_java_backend(
    *,
    backend_flag: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    is_available: Optional[Callable[[], bool]] = None,
    repo_root: Optional[Path] = None,
) -> bool:
    """True iff the scip-java backend should run for ``repo_root``."""
    env = environ if environ is not None else os.environ
    if "scip_java" in supplied_backends(repo_root, env):
        return True  # it reads an index given with --scip-index: nothing is launched
    decision = resolve_scip_java_optin(flag_choice=backend_flag, environ=env, repo_root=repo_root)
    if decision is not True:
        return False
    if is_available is None:
        from hypergumbo_core.scip_java_install import is_scip_java_available

        return is_scip_java_available(repo_root=repo_root)
    return is_available()
