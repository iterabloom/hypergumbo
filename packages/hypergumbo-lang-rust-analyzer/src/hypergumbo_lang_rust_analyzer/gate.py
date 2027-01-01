# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate for the SCIP-backed Rust analyzer.

The rust-analyzer backend runs only with a yes, because indexing executes
the analysed crate's ``build.rs`` and proc macros (it is also far slower
than tree-sitter, WI-zakub §4). Running it requires a yes and an available
binary.

1. A yes for this run. Its sources are ranked TIERS, not interchangeable
   alternatives (ADR-0045 ruling 4): the ``--backend rust-analyzer`` CLI
   flag outranks the ``HYPERGUMBO_RUST_ANALYZER`` environment variable in
   both directions, and a per-repo trust record (ADR-0045 ruling 7,
   :mod:`hypergumbo_core.backend_trust`) is consulted last. With none of
   them, the CLI asks before analysing (:mod:`hypergumbo_core.backend_consent`)
   and the answer reaches this gate in the variable. Truthy env
   values are :data:`hypergumbo_core.backend_selection.TRUTHY_VALUES`
   (``"1"`` / ``"true"`` / ``"yes"`` / ``"on"``, case-insensitive).
2. The ``rust-analyzer`` binary answers ``--version``, found outside the
   analysed repository (``PATH``, then hypergumbo's own ``bin``;
   :func:`hypergumbo_core.rust_analyzer_install.is_rust_analyzer_available`).

:func:`should_use_rust_analyzer_backend` is this backend's decision point;
the tier ORDERING and the truthy vocabulary themselves live in
:mod:`hypergumbo_core.backend_selection`, shared with every other backend.
``environ`` / ``is_available`` are injected so tests can exercise every branch
without mutating ``os.environ`` or shelling out to ``shutil.which``; production
callers pass ``None`` for both and pick up :data:`os.environ` + the real
availability check. The function is NOT pure when ``repo_root`` is supplied —
the trust tier reads a record from disk.

The split between this module and :mod:`graceful_degrade` is
intentional: graceful-degrade answers "the user asked; did it work?"
(handling runtime failures), while this gate answers "did the user
actually ask?" (handling opt-in). The analyzer-registry wrapper
(:mod:`.analyzer`) chains them in that order.
"""

from __future__ import annotations

import os
from typing import Callable, Mapping, Optional

from pathlib import Path

from hypergumbo_core.backend_selection import (
    RUST_ANALYZER_ENV_VAR,
    RUST_ANALYZER_OFF_FLAGS,
    RUST_ANALYZER_ON_FLAGS,
    resolve_optin,
    resolve_rust_analyzer_optin,
)
from hypergumbo_core.supplied_index import supplied_backends

#: Re-exported from :mod:`hypergumbo_core.backend_selection`, which owns the
#: name so the CLI can resolve the same choice without importing this
#: optional package. Kept as a module attribute because callers and tests
#: import it from here.
ENV_VAR_NAME = RUST_ANALYZER_ENV_VAR

# Backend-selector strings accepted by the --backend CLI flag. ``None`` /
# empty string means "use the default (tree-sitter rust.py)".
_RUST_ANALYZER_FLAG_VALUES = RUST_ANALYZER_ON_FLAGS

# Backend-selector strings that explicitly DESELECT the SCIP backend
# (ADR-0045 ruling 4). These are load-bearing rather than cosmetic: without
# them ``--backend tree-sitter`` would be a silent no-op that could not turn
# off a backend ``HYPERGUMBO_RUST_ANALYZER=1`` had turned on — which for this
# backend means the analysed repository's ``build.rs`` runs anyway, after the
# tool has told the user how to prevent exactly that.
_TREE_SITTER_FLAG_VALUES = RUST_ANALYZER_OFF_FLAGS


def _is_env_enabled(environ: Mapping[str, str]) -> bool:
    """Return True when the opt-in env var resolves to a truthy value.

    Delegates rather than re-deciding. Parsing the variable here as well as
    in :mod:`hypergumbo_core.backend_selection` would give truthiness two
    homes — the classic shape where the second home wins silently once the
    two drift.
    """
    return resolve_optin(
        flag_choice=None,
        environ=environ,
        env_var=ENV_VAR_NAME,
        on_flag_values=_RUST_ANALYZER_FLAG_VALUES,
        off_flag_values=_TREE_SITTER_FLAG_VALUES,
    ) is True


def _is_flag_enabled(backend_flag: Optional[str]) -> bool:
    """Return True when the caller-supplied ``--backend`` flag selects SCIP.

    Note the asymmetry with the resolver this delegates to: a flag that
    explicitly deselects the backend is ``False`` here and *also* ``False``
    from :func:`resolve_optin`, but for different reasons — here it merely
    "does not select SCIP", there it is a decision that outranks the
    environment. Callers wanting the second meaning must ask the resolver.
    """
    return resolve_optin(
        flag_choice=backend_flag,
        environ={},
        env_var=ENV_VAR_NAME,
        on_flag_values=_RUST_ANALYZER_FLAG_VALUES,
        off_flag_values=_TREE_SITTER_FLAG_VALUES,
    ) is True


def should_use_rust_analyzer_backend(
    *,
    backend_flag: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    is_available: Optional[Callable[[], bool]] = None,
    repo_root: Optional["Path"] = None,
) -> bool:
    """Return True iff the rust-analyzer backend should run.

    Two conditions must both hold:

    - The opt-in resolved to True. ``backend_flag`` and the
      ``HYPERGUMBO_RUST_ANALYZER`` env var are TIERS, not alternatives:
      the flag outranks the variable in both directions, so
      ``--backend tree-sitter`` turns the backend off even when the variable
      says on (ADR-0045 ruling 4). With ``repo_root`` given, a recorded
      per-repository TRUST decision is consulted below both (ruling 7) —
      the durable opt-in a global environment variable could never express.
      Ordering lives in
      :func:`hypergumbo_core.backend_selection.resolve_rust_analyzer_optin`,
      not here.
    - The ``rust-analyzer`` binary is found outside the analysed
      repository (so activating the backend cannot fail at spawn-time for a configuration
      error the user can fix with ``hypergumbo install-rust-analyzer``).

    When the user opted in but the binary is missing, this helper
    returns False silently — the opt-in is honoured up to the limits of
    what is installed, and the analyzer-registry wrapper falls through
    to ``rust.py``. Callers that want to warn the user about the
    mismatch should check the two conditions separately.
    """
    env = environ if environ is not None else os.environ
    if "rust_analyzer" in supplied_backends(repo_root, env):
        return True  # it reads an index given with --scip-index: nothing is launched
    decision = resolve_rust_analyzer_optin(
        flag_choice=backend_flag, environ=env, repo_root=repo_root,
    )
    if decision is not True:
        return False

    if is_available is None:
        from hypergumbo_core.rust_analyzer_install import (
            is_rust_analyzer_available,
        )
        return is_rust_analyzer_available(repo_root=repo_root)
    return is_available()
