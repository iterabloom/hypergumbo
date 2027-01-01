# SPDX-License-Identifier: AGPL-3.0-or-later
"""Precedence resolution for per-backend opt-in decisions (ADR-0045 ruling 4).

WHY THIS MODULE EXISTS. A multi-fidelity backend (ADR-0012) can be selected
from several places — a CLI flag, an environment variable, a project config
file and a user config file (ADR-0045 ruling 4 fixes the order:
**flag > env > project config > user config > built-in default**). The config
tiers exist for non-executing backends (scip_python, scip_typescript,
scip_go; the project tier may not carry scip_python's key or scip_go's,
ADR-0045 ruling 3); for
rust_analyzer and scip_java, whose indexing executes code, a per-repository
trust store fills that role instead. Before this module there was no single place that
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

THE FIVE BACKENDS. Each has its vocabulary here (``RUST_ANALYZER_*``,
``SCIP_PYTHON_*``, ``SCIP_TYPESCRIPT_*``, ``SCIP_GO_*``, ``SCIP_JAVA_*``;
``--backend tree-sitter`` turns all of them off) and a bound resolver.
:func:`resolve_scip_python_optin`, :func:`resolve_scip_typescript_optin` and
:func:`resolve_scip_go_optin` consult flag > env > ``[backends] <name>`` in
the config tiers (:func:`_config_tier`, project over user): none of the three
indexers executes the analysed code. :func:`resolve_rust_analyzer_optin` and
:func:`resolve_scip_java_optin` consult flag > env > the per-repository
trust grant (``backend_trust.read_decision``): rust-analyzer runs the crate's
``build.rs`` and proc macros, scip-java runs the project's Maven or Gradle
build.
:func:`resolved_backend_set` combines them into the names of the backends
that will actually run (on AND installed), the run configuration the
results-cache key is built from. The built-in default, the tier below all of
them, is off for rust_analyzer and scip_java and ON for scip_python,
scip_typescript and scip_go (``SCIP_PYTHON_DEFAULT``,
``SCIP_TYPESCRIPT_DEFAULT``, ``SCIP_GO_DEFAULT``, read through
:func:`scip_python_enabled`, :func:`scip_typescript_enabled` and
:func:`scip_go_enabled`): with nothing said, every run probes for the three
binaries.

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

#: The rust-analyzer/SCIP backend's selection vocabulary, owned here rather
#: than in ``hypergumbo-lang-rust-analyzer`` because the CLI must resolve the
#: same choice and cannot import that package — it is an optional extra that
#: is frequently absent. A second copy in the CLI is precisely the
#: two-homes-for-one-fact shape ADR-0045 ruling 4 was written to end.
RUST_ANALYZER_ENV_VAR = "HYPERGUMBO_RUST_ANALYZER"
RUST_ANALYZER_ON_FLAGS: FrozenSet[str] = frozenset(
    {"rust-analyzer", "rust_analyzer", "scip"},
)
RUST_ANALYZER_OFF_FLAGS: FrozenSet[str] = frozenset(
    {"tree-sitter", "tree_sitter", "default"},
)

#: The scip-python backend (WI-nanom): the second SCIP backend, and the
#: first that executes nothing — so ADR-0045 ruling 4's CONFIG tiers are
#: consulted for it, below the environment (``[backends] scip_python``).
SCIP_PYTHON_ENV_VAR = "HYPERGUMBO_SCIP_PYTHON"
SCIP_PYTHON_ON_FLAGS: FrozenSet[str] = frozenset(
    {"scip-python", "scip_python", "pyright"},
)
#: ``--backend tree-sitter`` turns EVERY such backend off: one flag, one
#: meaning. (``ast`` is the Python incumbent's backend name; accepted too.)
SCIP_PYTHON_OFF_FLAGS: FrozenSet[str] = RUST_ANALYZER_OFF_FLAGS | frozenset({"ast"})

#: The scip-typescript backend: the TypeScript compiler through
#: scip-typescript, for TypeScript and JavaScript. It executes nothing either,
#: so it has the same tiers as scip-python (``[backends] scip_typescript``).
SCIP_TYPESCRIPT_ENV_VAR = "HYPERGUMBO_SCIP_TYPESCRIPT"
SCIP_TYPESCRIPT_ON_FLAGS: FrozenSet[str] = frozenset(
    {"scip-typescript", "scip_typescript"},
)
SCIP_TYPESCRIPT_OFF_FLAGS: FrozenSet[str] = RUST_ANALYZER_OFF_FLAGS

#: The scip-go backend: the Go type checker through scip-go, for Go. It
#: executes nothing of the analysed repository, so it has scip-python's tiers
#: (``[backends] scip_go``, in the user's config only: it starts ``go`` with
#: the module as its directory).
SCIP_GO_ENV_VAR = "HYPERGUMBO_SCIP_GO"
SCIP_GO_ON_FLAGS: FrozenSet[str] = frozenset({"scip-go", "scip_go"})
SCIP_GO_OFF_FLAGS: FrozenSet[str] = RUST_ANALYZER_OFF_FLAGS

#: The scip-java backend: the Java and Kotlin compilers through scip-java
#: (Scala is not claimed). Indexing RUNS THE PROJECT'S OWN BUILD (Maven or
#: Gradle, with a compiler plugin), and the build executes the repository's
#: build scripts, so this backend has the rust-analyzer backend's tiers:
#: flag > environment > per-repository trust grant, never a config file
#: (ADR-0045 rulings 2 and 5).
SCIP_JAVA_ENV_VAR = "HYPERGUMBO_SCIP_JAVA"
SCIP_JAVA_ON_FLAGS: FrozenSet[str] = frozenset({"scip-java", "scip_java"})
SCIP_JAVA_OFF_FLAGS: FrozenSet[str] = RUST_ANALYZER_OFF_FLAGS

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


def _resolve_preference_optin(
    backend_name: str,
    env_var: str,
    on_flag_values: FrozenSet[str],
    off_flag_values: FrozenSet[str],
    *,
    flag_choice: Optional[str],
    environ: Optional[Mapping[str, str]],
    repo_root: Optional["Path"],
) -> Optional[bool]:
    """:func:`resolve_optin` for a backend whose opt-in is a PREFERENCE.

    Flag > environment > CONFIG tiers > built-in. The config tiers are
    consulted only with a ``repo_root`` in hand — they are the durable
    per-project / per-user opt-in a backend is allowed to have when its
    indexer executes nothing of the analysed repository (ADR-0045 ruling 5),
    where the Rust backend gets a trust store instead.
    """
    import os

    env = os.environ if environ is None else environ
    config_decision = None if repo_root is None else _config_tier(backend_name, repo_root, environ)
    return resolve_optin(
        flag_choice=flag_choice,
        environ=env,
        env_var=env_var,
        on_flag_values=on_flag_values,
        off_flag_values=off_flag_values,
        config_decision=config_decision,
    )


def resolve_scip_python_optin(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> Optional[bool]:
    """The scip-python backend's opt-in (pyright executes nothing: a preference)."""
    return _resolve_preference_optin(
        "scip_python", SCIP_PYTHON_ENV_VAR, SCIP_PYTHON_ON_FLAGS, SCIP_PYTHON_OFF_FLAGS,
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )


def resolve_scip_typescript_optin(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> Optional[bool]:
    """The scip-typescript backend's opt-in (the compiler executes nothing: a preference)."""
    return _resolve_preference_optin(
        "scip_typescript", SCIP_TYPESCRIPT_ENV_VAR,
        SCIP_TYPESCRIPT_ON_FLAGS, SCIP_TYPESCRIPT_OFF_FLAGS,
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )


def resolve_scip_go_optin(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> Optional[bool]:
    """The scip-go backend's opt-in (the Go type checker executes nothing: a preference)."""
    return _resolve_preference_optin(
        "scip_go", SCIP_GO_ENV_VAR, SCIP_GO_ON_FLAGS, SCIP_GO_OFF_FLAGS,
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )


#: The scip-typescript backend's built-in default, the tier below all the
#: others: ON. The TypeScript compiler executes nothing of the analysed
#: repository, and its probe and launch find no program the repository
#: supplies (``tool_path``), so with the binary installed a run uses it.
#: rust-analyzer and scip-java run the repository's code, so for them
#: installed means asked about (``backend_consent``). Read through :func:`scip_typescript_enabled`;
#: :func:`resolve_scip_typescript_optin` keeps answering ``None`` for "no tier
#: said", which the CLI's flag transport needs (``--backend rust-analyzer``
#: says nothing about this backend and must not require its binary).
SCIP_TYPESCRIPT_DEFAULT = True

#: The scip-python backend's: ON too, for the same reason. It starts ``pip``
#: and ``python`` with the repository as working directory, found outside it,
#: and runs none of the project's code, so the repository may not choose the
#: setting (ADR-0045 ruling 5's amendment) but a run need not ask.
SCIP_PYTHON_DEFAULT = True

#: The scip-go backend's: ON as well. The indexer runs the Go toolchain's
#: package loader (``go list``) with the network switched off and the C bridge
#: off, so it starts no compiler of C and downloads nothing, and it runs none
#: of the repository's code. ``go`` is found outside the repository but starts
#: with the module as its directory, so, as for scip-python, the repository
#: may not choose the setting and a run need not ask.
SCIP_GO_DEFAULT = True


def scip_python_enabled(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> bool:
    """Whether the scip-python backend is on: the chain's answer, else the default."""
    decision = resolve_scip_python_optin(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )
    return SCIP_PYTHON_DEFAULT if decision is None else decision


def scip_typescript_enabled(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> bool:
    """Whether the scip-typescript backend is on: the chain's answer, else the default."""
    decision = resolve_scip_typescript_optin(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )
    return SCIP_TYPESCRIPT_DEFAULT if decision is None else decision


def scip_go_enabled(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> bool:
    """Whether the scip-go backend is on: the chain's answer, else the default."""
    decision = resolve_scip_go_optin(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )
    return SCIP_GO_DEFAULT if decision is None else decision


def _resolve_trust_optin(
    backend_name: str,
    env_var: str,
    on_flag_values: FrozenSet[str],
    off_flag_values: FrozenSet[str],
    *,
    flag_choice: Optional[str],
    environ: Optional[Mapping[str, str]],
    repo_root: Optional["Path"],
) -> Optional[bool]:
    """:func:`resolve_optin` for a backend whose opt-in is a TRUST GRANT.

    Flag > environment > the per-repository trust store > built-in. The
    store is consulted only when the flag and the environment are both
    silent, and only with a ``repo_root`` in hand. No config tier: enabling
    something that executes the analysed repository's code is a trust grant,
    and ADR-0045 ruling 2 keeps it out of config entirely.
    """
    import os

    decision = resolve_optin(
        flag_choice=flag_choice,
        environ=os.environ if environ is None else environ,
        env_var=env_var,
        on_flag_values=on_flag_values,
        off_flag_values=off_flag_values,
    )
    if decision is not None or repo_root is None:
        return decision

    from .backend_trust import read_decision

    recorded = read_decision(repo_root, backend_name, environ=environ)
    return None if recorded is None else recorded.granted


def resolve_scip_java_optin(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> Optional[bool]:
    """The scip-java backend's opt-in: the build it runs executes code, so a trust grant."""
    return _resolve_trust_optin(
        "scip_java", SCIP_JAVA_ENV_VAR, SCIP_JAVA_ON_FLAGS, SCIP_JAVA_OFF_FLAGS,
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )


def resolve_rust_analyzer_optin(
    *,
    flag_choice: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional["Path"] = None,
) -> Optional[bool]:
    """:func:`resolve_optin` bound to the rust-analyzer backend's vocabulary.

    The one entry point both the CLI (which resolves the flag before argparse
    sees it) and the backend's own gate should use, so the two cannot come to
    disagree about what ``--backend tree-sitter`` means.

    ``repo_root`` adds the TRUST-STORE tier, consulted only when the flag and
    the environment are both silent (ADR-0045 rulings 4 and 7). It is below
    them and above the built-in default, and it is the tier that makes the
    opt-in durable per repository — the thing the global environment variable
    could never express (WI-sobig). Config tiers are deliberately absent for
    THIS backend: enabling something that executes the analysed repository's
    build scripts is a trust grant, and ruling 2 keeps it out of config
    entirely.

    Passing no ``repo_root`` skips the tier rather than guessing a path, so a
    caller analysing a cached map with no repository in hand simply gets the
    higher tiers.
    """
    return _resolve_trust_optin(
        "rust_analyzer", RUST_ANALYZER_ENV_VAR, RUST_ANALYZER_ON_FLAGS, RUST_ANALYZER_OFF_FLAGS,
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    )


#: Every name :func:`resolved_backend_set` can return, which is also the pass
#: id each backend's run carries in a survey's ``analysis_runs``. A reader of
#: a survey asks this which of its passes were backends.
BACKEND_NAMES: "tuple[str, ...]" = (
    "rust_analyzer", "scip_go", "scip_java", "scip_python", "scip_typescript",
)


def resolved_backend_set(
    *,
    repo_root: "Path",
    environ: Optional[Mapping[str, str]] = None,
    flag_choice: Optional[str] = None,
    is_available: Optional[Callable[[], bool]] = None,
    is_scip_python_available: Optional[Callable[[], bool]] = None,
    is_scip_typescript_available: Optional[Callable[[], bool]] = None,
    is_scip_go_available: Optional[Callable[[], bool]] = None,
    is_scip_java_available: Optional[Callable[[], bool]] = None,
) -> "tuple[str, ...]":
    """The SCIP backends that WILL RUN for ``repo_root``, as registration names.

    WI-givib (WI-gojum sub-component 3): the results cache is keyed on
    ``<fingerprint>/results/<state>/<analyzer_identity>``, and
    ``analyzer_identity`` hashes the INSTALLED code — which backends exist —
    not which were ENABLED, so a tree-sitter-only run and a two-arm run of
    one tree shared a cache dir and could return each other's artifact
    (user-visible since the merge pass: the two differ in node count). The
    enabled set is run configuration, like ``max_files``, and this is the one
    place it is resolved for the cache key.

    It names what will run, not what was asked for: each backend's answer
    comes from its own ADR-0045 ruling-4 chain (flag > environment > trust
    grant for rust_analyzer and scip_java; flag > environment > config > the
    ON default for scip_python, scip_typescript and scip_go), and it counts
    only when that backend's binary answers the probe its gate makes, because a backend
    on with no binary falls through to the tree-sitter arm (WI-luvud) and must
    be keyed as tree-sitter-only. A backend that reads an index given with
    ``--scip-index`` runs whatever its chain says, and nothing is probed for it
    (:mod:`.supplied_index`). A run that starts and
    produces nothing (a wasmtime-class OOM) cannot be known before it runs
    and is accepted as the residual.

    The vocabulary is owned here for the reason the module docstring gives —
    the CLI must resolve the same choice and cannot import the optional
    backend package. Each further backend adds its own clause beside these.
    """
    names: "list[str]" = []
    from .supplied_index import supplied_backends

    supplied = supplied_backends(repo_root, environ)
    if "rust_analyzer" in supplied:
        names.append("rust_analyzer")
    elif resolve_rust_analyzer_optin(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    ) is True:
        if is_available is None:
            from .rust_analyzer_install import is_rust_analyzer_available

            # The probe finds the binary outside the analysed repository.
            ra_available = is_rust_analyzer_available(repo_root=repo_root)
        else:
            ra_available = is_available()
        if ra_available:
            names.append("rust_analyzer")
    if "scip_python" in supplied:
        names.append("scip_python")
    elif scip_python_enabled(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    ):
        if is_scip_python_available is None:
            from .scip_python_install import is_scip_python_available as _probe

            py_available = _probe(repo_root=repo_root)
        else:
            py_available = is_scip_python_available()
        if py_available:
            names.append("scip_python")
    if "scip_typescript" in supplied:
        names.append("scip_typescript")
    elif scip_typescript_enabled(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    ):
        if is_scip_typescript_available is not None:
            ts_available = is_scip_typescript_available()
        else:
            from . import scip_typescript_install

            # The probe finds the binary outside the analysed repository.
            ts_available = scip_typescript_install.is_scip_typescript_available(
                repo_root=repo_root)
        if ts_available:
            names.append("scip_typescript")
    if "scip_go" in supplied:
        names.append("scip_go")
    elif scip_go_enabled(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    ):
        if is_scip_go_available is not None:
            go_available = is_scip_go_available()
        else:
            from . import scip_go_install

            # The probe finds the binary, and `go`, outside the analysed repository.
            go_available = scip_go_install.is_scip_go_available(repo_root=repo_root)
        if go_available:
            names.append("scip_go")
    if "scip_java" in supplied:
        names.append("scip_java")
    elif resolve_scip_java_optin(
        flag_choice=flag_choice, environ=environ, repo_root=repo_root,
    ) is True:
        if is_scip_java_available is None:
            from .scip_java_install import is_scip_java_available as _java_probe

            java_available = _java_probe(repo_root=repo_root)
        else:
            java_available = is_scip_java_available()
        if java_available:
            names.append("scip_java")
    return tuple(names)
