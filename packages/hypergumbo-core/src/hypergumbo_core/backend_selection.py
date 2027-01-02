# SPDX-License-Identifier: AGPL-3.0-or-later
"""Precedence resolution for per-backend opt-in decisions (ADR-0045 ruling 4).

WHY THIS MODULE EXISTS. A multi-fidelity backend (ADR-0012) can be selected
from several places — a CLI flag, an environment variable, a project config
file and a user config file (ADR-0045 ruling 4 fixes the order:
**flag > env > project config > user config > built-in default**). The config
tiers exist for the backends that only read the repository (the project tier
may not carry the key of one that starts programs in the project, ADR-0045
ruling 3); for a backend whose indexing executes code, a per-repository trust
store fills that role instead. Before this module there was no single place that
owned that ordering, and the CLI expressed the flag by *writing the
environment variable*, which erased the distinction between the two highest
tiers entirely. The observable consequence was not theoretical:
``--backend tree-sitter`` did not disable a backend that
``HYPERGUMBO_RUST_ANALYZER=1`` had enabled, so the opt-out the tool advertises
in its own warning was inert — and for the SCIP backend that warning is a
*security* disclosure, because indexing executes the analysed repository's
``build.rs`` and proc macros as the invoking user. A user who exported the
variable (then the only durable opt-in hypergumbo offered) and then deliberately
opted out for one untrusted repo executed its build scripts anyway.

ONE RESOLVER FOR EVERY BACKEND. :func:`backend_decision` takes the backend's
name and reads its flag spellings and its variable from
:data:`.type_backends.TYPE_BACKENDS` (``--backend tree-sitter`` turns all of
them off). Below the flag and the environment, a backend whose indexer only
reads the repository is a preference: ``[backends] <name>`` in the config
tiers decides (:func:`_config_tier`, project over user). One whose indexer may
run the repository's code is a trust grant: the per-repository store decides
(``backend_trust.read_decision``), and no config file can.
:func:`backend_enabled` adds the built-in default below all of them: ON for an
indexer that runs none of the repository's code, off for the others, whose
being installed means being asked about (``backend_consent``).
:func:`resolved_backend_set` names the backends that will actually run (on AND
installed), the run configuration the results-cache key is built from.

THE THREE-VALUED RETURN IS THE POINT. :func:`resolve_optin` returns
``True`` / ``False`` / ``None``, where ``None`` means *no tier consulted so far
expressed an opinion* and ``False`` means *a tier said no*. Both callers
observe the difference, because a lower tier is consulted only on ``None``: for
scip_python an environment ``False`` returns before the config tier's answer,
so ``HYPERGUMBO_SCIP_PYTHON=0`` beats a config file that says on; for
rust_analyzer a ``None`` falls through to the trust store while a ``False``
does not, so an explicit ``HYPERGUMBO_RUST_ANALYZER=0`` cannot be overridden by
a recorded trust grant. A two-valued version that collapsed "said no" into "no
opinion" would silently re-enable a backend the user had turned off — for the
Rust backend, code execution — which is why the distinction is pinned by tests
in this package.

UNRECOGNISED VALUES FAIL SAFE, AND FAIL AS A DECISION. The shipped gate read
"anything not truthy" as not-enabled. This module preserves that (``garbage``
and ``""`` resolve to ``False``, not ``None``) so that neither a config tier
nor the trust store can turn the backend on for a user whose environment
variable says something the parser did not understand. Fail safe; and fail
loudly enough that a lower tier is not asked.

ON THE ENVIRONMENT VARIABLE AS A TRANSPORT. The CLI still writes the resolved
decision into the environment variable, because the gate runs deep inside the
analyzer registry and threading a parameter to it would touch every caller.
That is sound *only* under a rule this module's callers must keep: **the CLI
may write the variable only with a decision that came from a tier ABOVE it**
— in practice, the flag, or the answer typed at ``backend_consent``'s
question, which is asked only while the variable is unset. Writing a decision sourced from a config tier into
the variable would make it shadow the environment it is supposed to lose to,
which is the same class of bug as the one above, pointed the other way.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, FrozenSet, Mapping, Optional

from .type_backends import TYPE_BACKENDS, type_backend

#: Environment-variable values meaning "yes, opt in" (case-insensitive,
#: surrounding whitespace ignored). Matches the set the shipped
#: rust-analyzer gate already accepted — widening or narrowing it here would
#: change who has a backend enabled without anyone requesting it.
TRUTHY_VALUES: FrozenSet[str] = frozenset({"1", "true", "yes", "on"})


def _resolve_flag_tier(
    flag_choice: Optional[str],
    on_flag_values: FrozenSet[str],
    off_flag_values: FrozenSet[str],
) -> Optional[bool]:
    """Decide from the CLI flag alone, or ``None`` if it says nothing.

    A flag naming neither backend (``--backend other``) is *no opinion*, not a
    refusal: reading an unrecognised spelling as "off" would let a typo
    silently override an explicit opt-in from a lower tier.
    """
    if flag_choice is None:
        return None
    normalised = flag_choice.strip().lower()
    if normalised in on_flag_values:
        return True
    if normalised in off_flag_values:
        return False
    return None


def _resolve_env_tier(
    environ: Mapping[str, str], env_var: str,
) -> Optional[bool]:
    """Decide from the environment variable alone, or ``None`` if unset.

    Presence is the decision boundary — an *unset* variable is silence, while
    a variable set to anything at all is an answer (see the module docstring on
    failing safe).
    """
    if env_var not in environ:
        return None
    return environ[env_var].strip().lower() in TRUTHY_VALUES


def resolve_optin(
    *,
    flag_choice: Optional[str],
    environ: Mapping[str, str],
    env_var: str,
    on_flag_values: FrozenSet[str],
    off_flag_values: FrozenSet[str],
    config_decision: Optional[bool] = None,
) -> Optional[bool]:
    """Resolve a backend opt-in across the tiers.

    Returns ``True`` (run it), ``False`` (a tier explicitly said no), or
    ``None`` (nothing has an opinion — a lower-precedence tier may still
    decide, and with none left the built-in default applies).

    Tiers are consulted highest-first and the first opinion wins: the flag,
    the environment, then ``config_decision`` — the CONFIG tiers' answer,
    already merged project-over-user by :func:`_config_tier` (ADR-0045
    rulings 1, 3 and 4; wired for the first non-executing backend,
    WI-nanom). It sits inside this function, below the environment, rather
    than at the call sites — which is how the flag/environment conflation
    this module replaced came about in the first place. A backend whose
    opt-in is a TRUST grant passes no config decision (ruling 2).
    """
    decision = _resolve_flag_tier(flag_choice, on_flag_values, off_flag_values)
    if decision is not None:
        return decision
    decision = _resolve_env_tier(environ, env_var)
    if decision is not None:
        return decision
    return config_decision


def _config_tier(
    backend_name: str, repo_root: "Path", environ: Optional[Mapping[str, str]],
) -> Optional[bool]:
    """``[backends] <backend_name>`` from the two config tiers, project winning.

    Abstains (``None``) on a file the loader refuses: the gate runs deep
    inside the analyzer registry, and ``run_survey`` has already validated
    the same files before any analysis — a bad key is reported there, with
    the file named, at exit 2. Abstaining here keeps a library caller from
    crashing in a place that cannot explain the error.
    """
    from .user_config import ConfigError, load_layered_config

    try:
        config = load_layered_config(repo_root=repo_root, environ=environ)
    except ConfigError:
        return None
    return config.backends.get(backend_name)


def backend_decision(
    backend: str,
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> Optional[bool]:
    """What the tiers say about ``backend``: yes, no, or nothing (``None``).

    The one entry point both the CLI (which resolves the flag before argparse
    sees it) and a backend's own gate use, so the two cannot come to disagree
    about what ``--backend tree-sitter`` means. ``None`` is kept apart from the
    default for the CLI's sake: ``--backend rust-analyzer`` says nothing about
    the other backends and must not require their programs.

    The tier below the environment is consulted only with a ``repo_root`` in
    hand, rather than guessing a path. For a backend that may run the
    repository's code it is the recorded grant, consulted only while the flag
    and the environment are both silent; no config file enables such a backend
    (ADR-0045 rulings 2, 4 and 7). For the others it is the config tiers.
    """
    import os

    one = type_backend(backend)
    env = os.environ if environ is None else environ
    preference = one.runs_code is None
    decision = resolve_optin(
        flag_choice=flag_choice, environ=env, env_var=one.variable,
        on_flag_values=one.on_flags, off_flag_values=one.off_flags,
        config_decision=_config_tier(one.name, repo_root, environ) if preference and repo_root is not None else None,
    )
    if decision is not None or preference or repo_root is None:
        return decision

    from .backend_trust import read_decision

    recorded = read_decision(repo_root, one.name, environ=environ)
    return None if recorded is None else recorded.granted


def backend_enabled(
    backend: str,
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> bool:
    """Whether ``backend`` is on: what the tiers say, else its default."""
    decision = backend_decision(backend, flag_choice=flag_choice, environ=environ, repo_root=repo_root)
    return type_backend(backend).on_by_default(repo_root) if decision is None else decision


def backend_runs(
    backend: str,
    repo_root: Optional["Path"],
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    has_program: Optional[Callable[[str], bool]] = None,
) -> bool:
    """Whether ``backend`` runs on ``repo_root``: every backend's gate.

    One that reads an index given with ``--scip-index`` runs whatever its
    switch says, since nothing is launched (:mod:`.supplied_index`). Otherwise
    it runs when it is on and its program answers outside ``repo_root``.
    ``has_program`` stands in for that probe (tests).
    """
    from .supplied_index import supplied_backends

    one = type_backend(backend)
    if one.name in supplied_backends(repo_root, environ):
        return True
    if not backend_enabled(one.name, flag_choice=flag_choice, environ=environ, repo_root=repo_root):
        return False
    return one.has_program(repo_root) if has_program is None else has_program(one.name)


#: Every name :func:`resolved_backend_set` can return, which is also the pass
#: id each backend's run carries in a survey's ``analysis_runs``. A reader of
#: a survey asks this which of its passes were backends.
BACKEND_NAMES: "tuple[str, ...]" = tuple(sorted(one.name for one in TYPE_BACKENDS))


def resolved_backend_set(
    *,
    repo_root: "Path",
    environ: Optional[Mapping[str, str]] = None,
    flag_choice: Optional[str] = None,
    has_program: Optional[Callable[[str], bool]] = None,
) -> "tuple[str, ...]":
    """The type backends that WILL RUN for ``repo_root``, as registration names.

    The results cache is keyed on
    ``<fingerprint>/results/<state>/<analyzer_identity>``, and
    ``analyzer_identity`` hashes the INSTALLED code -- which backends exist --
    not which were ENABLED. Without this set in the key, a tree-sitter-only run
    and a two-arm run of one tree would share a cache directory and return each
    other's artifact, which differ in node count. The enabled set is run
    configuration, like ``max_files``, and this is the one place it is resolved
    for the cache key.

    It names what will run, not what was asked for (:func:`backend_runs`,
    the gate each backend itself asks): a backend with no program falls
    through to the tree-sitter arm and must be keyed as tree-sitter-only. A
    run that starts and produces nothing cannot be known before it runs and is
    accepted as the residual.
    """
    return tuple(
        one.name for one in TYPE_BACKENDS
        if backend_runs(
            one.name, repo_root, flag_choice=flag_choice, environ=environ, has_program=has_program)
    )
