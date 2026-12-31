# SPDX-License-Identifier: AGPL-3.0-or-later
"""User and project configuration files (ADR-0045 rulings 1, 2, 3, 5; ADR-0057 §5 [merge]; ADR-0004 trace_deps and test_input_dirs; ADR-0061 ruling 4).

WHAT THIS IS FOR, AND WHAT IT DELIBERATELY REFUSES TO HOLD. Two tiers of
TOML file hold preferences that would otherwise be repeated on every
invocation or exported through the environment — ``--io-primitives`` for a
project with authored I/O overlays, for example. The project tier's
``io_primitives`` are catalogue data supplied by the analysed repository, so
they are kept apart (``LayeredConfig.in_repo_io_primitives``) and load only
when the operator opts in with ``--in-repo-catalogues`` or a recorded
``trust-catalogues`` grant (ADR-0061 ruling 4).

It also, and more importantly, refuses to hold one particular kind of setting.
The SCIP Rust backend indexes by **executing the analysed crate's ``build.rs``
and proc macros as the invoking user**, so enabling it is not a preference —
it is a grant of arbitrary code execution. ``$XDG_CONFIG_HOME`` is a directory
people deliberately sync between machines and commit to dotfiles repositories;
that portability is the entire point of it, and it is disqualifying here. A
``rust_analyzer = true`` line in a synced config would opt every Rust
repository on every machine into running build scripts — the same hazard as
exporting the environment variable globally (WI-sobig), reached by a nicer
route. Those settings live in a separate trust store outside this file, and
this module raises rather than accepting them. The other half of ruling 5:
a ``backends.<name> = true|false`` opt-in for a backend that declares
``executes_analysed_code=False`` (scip-python, scip-typescript, scip-go)
is an ordinary preference, accepted in the user tier, and in the project tier
(replacing the user tier per key) unless the backend also declares
``starts_programs_in_project`` (scip-python: its index run starts pip and
python with the project as working directory, where a version manager's
shim lets the project choose the program; scip-go: its index run starts
``go`` the same way), when ruling 3 refuses it there.

TWO RULES, TWO SETS. :func:`trust_only_settings` (ruling 2) is refused in
**every** tier because the fact does not belong in config at all.
:func:`project_forbidden_settings` (ruling 3) is refused only from the project
tier, because a repository must not be able to make a security decision
*about itself* — the inversion of ADR-0016 §35 / ADR-0017 §370, where
project-local overlays deliberately outrank built-ins (correct for catalogs,
exactly backwards for a gate). Both are registry-derived. The second is the
first plus every backend declaring ``starts_programs_in_project``: with the
packages installed, ``backends.rust_analyzer`` and ``backends.scip_java`` in
every tier, and ``backends.scip_python`` and ``backends.scip_go`` in the
project tier. A refused key
is refused whatever its value, ``false`` included, as ruling 3 states it
(a key, not a value); the message names the key, the file and where the
user may set it instead.

ONE KEY ONLY THE PROJECT TIER MAY CARRY. ``test_input_dirs`` lists the
directories of the analysed repository that hold test input (ADR-0004 point
10): a statement about one repository's layout, meaningless in a file that
follows the user to every repository, so the user tier refuses it. Each entry
must be a literal repository-relative directory that exists; the checks and
how the declaration reaches every test-code predicate are in
:mod:`.declared_test_inputs`. It loads by default, like the preferences:
it executes nothing, and every run that applies it says so (stderr, the
sketch Overview, ``supply_chain_summary.declared_test_inputs``).

UNKNOWN KEYS RAISE. A silently-dropped setting is how someone spends an
afternoon believing a preference is in effect; the same reasoning ADR-0045
ruling 2 gives for rejecting a trust key loudly rather than ignoring it. The
cost is forward compatibility — an older hypergumbo reading a newer config
refuses it instead of degrading — and that is the tradeoff ADR-0045 OQ4
(schema versioning) is open on. Loud is the safer of the two failure modes
while it stays open: a later key may be a withholding gate, and a warning
would let an older version skip it without anyone noticing.

Because that cost is real, a refusal whose likeliest cause is an OLDER
HYPERGUMBO says so (:func:`_newer_version_hint`): an unknown key, an
attribute ``[merge.prefer_by_attribute]`` does not arbitrate, and a backend
no installed analyzer declares (where the message names the missing package
as the other cause). It names the running version, read from the package when
the refusal is raised, so the reader can compare it with whatever wrote the
file. A wrong type, an out-of-range level, a malformed ``trace_deps`` or
``test_input_dirs`` entry, a trust key and a user-tier ``test_input_dirs`` are
refused WITHOUT the hint: each is wrong in every version that knows the key,
and naming an upgrade there would send the reader the wrong way.

RESULTS-CACHE KEY. :func:`config_cache_token` digests the WHOLE bytes of
both tiers into the survey cache key (through :func:`file_digest_token`,
which ``catalogue_home`` also uses), because neither file is repository
source that the repo-state hash covers. Whole-file rather than known keys,
so a key added later cannot be forgotten and a file the loader refuses
still misses the cache; entries are keyed by label (``user`` /
``project``), not by absolute path, so moving a home does not churn the key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, Mapping, Optional, Tuple, Union

from .declared_test_inputs import SETTING as _TEST_INPUT_DIRS
from .declared_test_inputs import validate_entries as _validate_test_input_dirs
from .discovery import TraceDeps

# ``tomllib`` is stdlib from Python 3.11. Every package here declares
# ``requires-python = ">=3.10"``, so a BARE top-level import breaks the declared
# minimum -- and this module is imported broadly enough that the failure is not
# graceful: on py3.10 the ``ModuleNotFoundError`` fails most of the test suite,
# not one feature. The other ``tomllib`` sites (``profile.py``,
# ``linkers/subprocess_cli.py``, the mainstream package's ``py_deps.py``) carry
# the same fallback.
try:  # pragma: no cover - the branch taken depends on the interpreter
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - py3.10 fallback
    import tomli as tomllib

#: The dotted prefix under which a backend opt-in would be spelled. Every
#: trust-only key has it, which is what lets :func:`_validate` skip analyzer
#: discovery for a file that names no backend at all.
_BACKENDS_PREFIX = "backends."


def backends_executing_analysed_code() -> FrozenSet[str]:
    """Backends whose activation executes code from the analysed repository.

    Their opt-in is a trust grant rather than a preference (ADR-0045 ruling
    5). The bit is DECLARED per backend on its ``@register_analyzer`` call
    (``executes_analysed_code=True``; ADR-0057 §10 / WI-hohuh) and this
    function derives the set from the registry, so a backend added later
    lands in the right store by describing itself instead of by someone
    remembering to update a list; a hardcoded list here is exactly what
    ruling 5 forbids. ``scip-python`` performs pure static inference and
    executes nothing, so it declares ``False`` and is an ordinary preference
    (WI-nanom).

    Consequence worth knowing: with the SCIP package not installed there is
    no ``rust_analyzer`` registration, so ``backends.rust_analyzer`` in a
    config file is refused as an UNKNOWN setting rather than as a trust key.
    Still refused — fail closed — but the message does not claim a trust
    store for a backend that is not there.
    """
    # Local import: the registry imports ``ir``; keep this module importable
    # without the analyzer graph until a caller actually asks.
    from .analyze.registry import backends_executing_analysed_code as _declared
    from .analyze.registry import ensure_discovered

    ensure_discovered()
    return _declared()


def trust_only_settings() -> FrozenSet[str]:
    """Settings no config tier may carry, at all (ruling 2)."""
    return frozenset(
        f"{_BACKENDS_PREFIX}{name}" for name in backends_executing_analysed_code()
    )


def config_optin_backend_settings() -> FrozenSet[str]:
    """``backends.<name>`` keys a config tier MAY carry (ruling 5, other half).

    Derived from the registry's :func:`~.analyze.registry.config_optin_backends`
    — the alternative arms that declare ``executes_analysed_code=False``
    (scip-python, WI-nanom; scip-typescript; scip-go). A preference: allowed in the
    user tier, and in the project tier unless :func:`project_forbidden_settings`
    names it.
    """
    from .analyze.registry import config_optin_backends, ensure_discovered

    ensure_discovered()
    return frozenset(f"{_BACKENDS_PREFIX}{name}" for name in config_optin_backends())


def project_forbidden_settings() -> FrozenSet[str]:
    """Settings the PROJECT tier may not carry (ruling 3). A superset of
    :func:`trust_only_settings` by construction: anything that cannot live
    in config at all certainly cannot live in a file the analysed repository
    ships. It adds the key of every backend declaring
    ``starts_programs_in_project``: a repository that could turn one on
    would choose a program the run starts."""
    from .analyze.registry import backends_starting_programs_in_project

    return trust_only_settings() | frozenset(
        f"{_BACKENDS_PREFIX}{name}" for name in backends_starting_programs_in_project()
    )

#: Recognised settings and the type each must have. Membership is the
#: allow-list; see the module docstring on why an unknown key raises.
#: ``merge.*`` is the ADR-0057 §5 arbitration default (WI-hukuf): a
#: preference, allowed in both tiers, validated by :func:`_validate_merge`.
#: ``trace_deps`` is the ADR-0004 §"Installed dependency source" opt-in
#: (``--trace-deps``): a list of package names or the string ``"all"``. A
#: preference -- it costs parse time and executes nothing -- so both tiers may
#: carry it, and the project tier replaces the user tier's value.
#: ``test_input_dirs`` (ADR-0004 point 10) lists the directories of THIS
#: repository that hold test input: a fact about one repository's layout,
#: so the project tier alone may carry it.
_KNOWN_SETTINGS: Dict[str, Union[type, Tuple[type, ...]]] = {
    "io_primitives": list,
    "test_input_dirs": list,
    "trace_deps": (str, list),
    "merge.prefer": list,
    "merge.corroborated_confidence": (int, float),
    "merge.superseded_stub_rank_factor": (int, float),
}

#: ``[merge.prefer_by_attribute]`` — one list per arbitrated attribute.
_MERGE_BY_ATTRIBUTE_PREFIX = "merge.prefer_by_attribute."
_MERGE_PREFIX = "merge."


def _newer_version_hint(*, backend: Optional[str] = None) -> str:
    """The sentence that names an older hypergumbo as the likely cause.

    The version is read from the package each time, never written into the
    message: ``hypergumbo --version`` prints the same attribute, so the two
    cannot disagree. ``backend`` names a backend nothing declares, whose
    other likely cause is that the package providing it is not installed.
    """
    from . import __version__

    newer = (
        f"this file may need a newer hypergumbo (this is hypergumbo {__version__})"
    )
    if backend is None:
        return f" {newer[0].upper()}{newer[1:]}."
    return (
        f" The package that provides backend '{backend}' may not be "
        f"installed, or {newer}."
    )


def _type_name(expected: Union[type, Tuple[type, ...]]) -> str:
    if isinstance(expected, tuple):
        return " or ".join(t.__name__ for t in expected)
    return expected.__name__


def _arbitrated_attributes() -> FrozenSet[str]:
    """The attributes ``[merge.prefer_by_attribute]`` may name — the merge
    pass's TRACKED_ATTRIBUTES. Local import: only a file naming the table
    pays for the analyzer graph."""
    from .analyze.merge_producers import TRACKED_ATTRIBUTES

    return frozenset(TRACKED_ATTRIBUTES)


def _declared_backends() -> FrozenSet[str]:
    """Every backend some registered analyzer declares (``tree-sitter``,
    ``scip``, ``ast``, …) — what a ``merge.prefer`` entry must name."""
    from .analyze.registry import ensure_discovered, get_all_analyzers

    ensure_discovered()
    return frozenset(a.backend for a in get_all_analyzers() if a.backend)


def _validate_merge(setting: str, value: Any, path: Path) -> None:
    """A backend order names declared backends; a level lies in [0, 1]."""
    if isinstance(value, list):
        backends = _declared_backends()
        for entry in value:
            if not isinstance(entry, str):
                raise ConfigError(
                    f"{path}: '{setting}' entries must be backend names (strings), got {entry!r}.",
                )
            if entry not in backends:
                raise ConfigError(
                    f"{path}: '{setting}' names backend '{entry}', which no registered "
                    f"analyzer declares. Declared backends: {', '.join(sorted(backends))}."
                    + _newer_version_hint(backend=entry),
                )
        return
    if not 0 <= value <= 1:
        raise ConfigError(f"{path}: '{setting}' must be between 0 and 1, got {value!r}.")

_USER_CONFIG_BASENAME = "config.toml"
#: NOT ``.hypergumbo/config.toml``. ``.hypergumbo`` is already an OUTPUT
#: artifact name carried in discovery.py's ignore list, and configuration
#: living inside an ignored output directory invites a cleanup step to delete
#: it.
_PROJECT_CONFIG_BASENAME = ".hypergumbo.toml"


class ConfigError(Exception):
    """A configuration file exists but cannot be honoured.

    Always names the offending file, because two tiers mean "which file did
    this come from?" is the reader's first question.
    """


@dataclass
class LayeredConfig:
    """Merged settings, with list-valued settings in ASCENDING precedence.

    Ascending rather than descending because the one consumer today,
    :func:`hypergumbo_core.commands.io_catalogs._resolve_io_overlay_layers`,
    documents that a later path wins on qualified-name collision — so concatenation order *is*
    precedence order, and reversing here would invert it silently.
    """

    #: The USER tier's ``io_primitives`` paths (``config.toml``).
    io_primitives: "list[Path]" = field(default_factory=list)
    #: The PROJECT tier's ``io_primitives`` paths (``<repo>/.hypergumbo.toml``).
    #: Catalogue data inside the analysed repository, so it is kept apart and
    #: loads only when the operator opts in (ADR-0061 ruling 4, INV-hamin);
    #: ``commands.io_catalogs._resolve_io_overlay_layers`` places it above the
    #: user tier when it does.
    in_repo_io_primitives: "list[Path]" = field(default_factory=list)
    #: ``[merge]`` (ADR-0057 §5, WI-hukuf). Scalar-valued: the project tier
    #: REPLACES the user tier key by key — an order cannot be concatenated.
    merge_prefer: "tuple[str, ...]" = ()
    merge_prefer_by_attribute: "dict[str, tuple[str, ...]]" = field(default_factory=dict)
    merge_corroborated_confidence: Optional[float] = None
    merge_superseded_stub_rank_factor: Optional[float] = None
    #: ``[backends] <name> = true|false`` for the non-executing opt-in
    #: backends (ADR-0045 ruling 5 / WI-nanom); project replaces user per key.
    backends: "dict[str, bool]" = field(default_factory=dict)
    #: ``trace_deps`` (ADR-0004 §"Installed dependency source"); the project
    #: tier replaces the user tier. ``--trace-deps`` outranks both.
    trace_deps: TraceDeps = field(default_factory=TraceDeps)
    #: ``test_input_dirs`` (ADR-0004 point 10), project tier only: normalised,
    #: de-duplicated, sorted repository-relative directories.
    test_input_dirs: "tuple[str, ...]" = ()


def user_config_path(
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """``$XDG_CONFIG_HOME/hypergumbo/config.toml``, or the XDG default.

    ``environ`` and ``home`` are injected rather than read from the process so
    tests do not have to mutate global state — the same shape
    :mod:`hypergumbo_core.safety_zones` already uses for ``XDG_CACHE_HOME``.
    """
    import os

    env = os.environ if environ is None else environ
    base = env.get("XDG_CONFIG_HOME")
    root = Path(base) if base else (home or Path.home()) / ".config"
    return root / "hypergumbo" / _USER_CONFIG_BASENAME


def project_config_path(repo_root: Path) -> Path:
    """``<repo>/.hypergumbo.toml`` (see :data:`_PROJECT_CONFIG_BASENAME`)."""
    return Path(repo_root) / _PROJECT_CONFIG_BASENAME


#: Hashed in place of a file's bytes when it cannot be read, so an unreadable
#: input still yields a key and not a crash (the run that reads it reports it).
_UNREADABLE = b"\x00hypergumbo:unreadable-file\x00"


def file_digest_token(prefix: str, entries: "list[tuple[str, Path]]") -> str:
    """``<prefix>-<12 hex>`` over ``(label, sha256(bytes))`` pairs, or ``""``.

    The results-cache key's digest of user files the analysis reads (this
    module's config tiers, ``catalogue_home``'s analysis-stage channels). The
    label names the file without its absolute location, so moving a home does
    not churn the key; the pairs are sorted so listing order cannot either.
    ``""`` for no files, which leaves the key exactly as it was before any
    user file existed.
    """
    import hashlib

    if not entries:
        return ""
    pairs = []
    for label, path in entries:
        try:
            data = path.read_bytes()
        except OSError:
            data = _UNREADABLE
        pairs.append(f"{label}\x00{hashlib.sha256(data).hexdigest()}")
    digest = hashlib.sha256("\n".join(sorted(pairs)).encode()).hexdigest()
    return f"{prefix}-{digest[:12]}"


def config_cache_token(
    repo_root: Path, environ: Optional[Mapping[str, str]] = None,
) -> str:
    """Results-cache key component for both config tiers' bytes, or ``""``.

    The analysis reads these files (``trace_deps``, the ``[merge]`` arbitration
    policy, the ``[backends]`` opt-ins), and the repo state hash is no
    substitute for this component: ``config.toml`` lives outside the
    repository, and ``.hypergumbo.toml`` is hashed there only where discovery
    walks it (the VCS may ignore it). The WHOLE file is digested
    rather than the keys known to shape analysis today, so a key added later
    cannot be forgotten here, and a file the loader refuses moves the key too:
    the run that reports it at exit 2 is not skipped by a cache hit. The cost
    is a re-survey after an edit to a command-stage key (``io_primitives``).
    """
    entries = [
        (label, path)
        for label, path in (
            ("user", user_config_path(environ=environ)),
            ("project", project_config_path(repo_root)),
        )
        if path.is_file()
    ]
    return file_digest_token("cfg", entries)


def _flatten(raw: Mapping[str, Any], prefix: str = "") -> Dict[str, Any]:
    """Dotted-key view of a nested TOML table.

    The deny-lists are expressed as dotted names (``backends.rust_analyzer``)
    so that one string identifies a setting regardless of whether the file
    spells it as a table or inline, and so an error message can quote back
    exactly what the user must remove.
    """
    flat: Dict[str, Any] = {}
    for key, value in raw.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, prefix=f"{dotted}."))
        else:
            flat[dotted] = value
    return flat


def _read_toml(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as handle:
            return dict(tomllib.load(handle))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: not valid TOML — {exc}") from exc
    except OSError as exc:  # pragma: no cover - unreadable file, OS-dependent
        raise ConfigError(f"{path}: could not be read — {exc}") from exc


def _validate(flat: Mapping[str, Any], path: Path, *, is_project: bool) -> None:
    """Enforce rulings 2 and 3, then the allow-list. Order matters.

    The trust checks run FIRST so that a file carrying both a trust key and a
    typo reports the trust key: that is the one with a security consequence,
    and it is the one whose fix (move it to the trust store) is not obvious
    from the message about the typo.
    """
    names_a_backend = any(setting.startswith(_BACKENDS_PREFIX) for setting in flat)
    trust_only = trust_only_settings() if names_a_backend else frozenset()
    project_forbidden = project_forbidden_settings() if names_a_backend else frozenset()
    config_backends = config_optin_backend_settings() if names_a_backend else frozenset()
    for setting in sorted(flat):
        if setting in trust_only:
            raise ConfigError(
                f"{path}: '{setting}' cannot be set in a configuration file. "
                f"Enabling this backend runs the analysed repository's build "
                f"scripts as you, so it is a per-repository TRUST decision "
                f"and is recorded in hypergumbo's trust store, not in config "
                f"— a config file is designed to be copied between machines "
                f"and a trust grant must not be.",
            )
        if is_project and setting in project_forbidden:
            raise ConfigError(
                f"{path}: '{setting}' cannot be set by the repository being "
                f"analysed: this backend's index run starts programs with the "
                f"repository as their working directory, where the repository "
                f"could choose which program runs. Remove the line from this "
                f"file; to use the backend, turn it on yourself with --backend, "
                f"its HYPERGUMBO_ environment variable, or '[backends]' in your "
                f"own config.toml.",
            )
    for setting, value in sorted(flat.items()):
        expected: Union[type, Tuple[type, ...], None]
        if setting in config_backends:
            expected = bool
        elif setting.startswith(_MERGE_BY_ATTRIBUTE_PREFIX):
            attribute = setting[len(_MERGE_BY_ATTRIBUTE_PREFIX):]
            attributes = _arbitrated_attributes()
            if attribute not in attributes:
                raise ConfigError(
                    f"{path}: '{setting}': '{attribute}' is not an arbitrated "
                    f"attribute. Arbitrated attributes: {', '.join(sorted(attributes))}."
                    + _newer_version_hint(),
                )
            expected = list
        else:
            expected = _KNOWN_SETTINGS.get(setting)
        if expected is None:
            known = ", ".join(sorted(_KNOWN_SETTINGS))
            backend = (
                setting[len(_BACKENDS_PREFIX):]
                if setting.startswith(_BACKENDS_PREFIX) else None
            )
            raise ConfigError(
                f"{path}: unknown setting '{setting}'. Known settings: "
                f"{known}." + _newer_version_hint(backend=backend),
            )
        # bool is an int subclass; a level spelled `true` is a typo, not 1.
        if not isinstance(value, expected) or (isinstance(value, bool) and expected is not bool):
            raise ConfigError(
                f"{path}: '{setting}' must be a {_type_name(expected)}, got "
                f"{type(value).__name__}.",
            )
        if setting.startswith(_MERGE_PREFIX):
            _validate_merge(setting, value, path)
        if setting == "trace_deps":
            _validate_trace_deps(value, path)
        if setting == _TEST_INPUT_DIRS:
            _validate_test_inputs(value, path, is_project=is_project)


def _validate_test_inputs(value: "list[Any]", path: Path, *, is_project: bool) -> None:
    """Project tier only; each entry an existing directory inside the repo."""
    if not is_project:
        raise ConfigError(
            f"{path}: '{_TEST_INPUT_DIRS}' names directories of one repository, "
            f"so it belongs in that repository's .hypergumbo.toml, not here.",
        )
    try:
        _validate_test_input_dirs(value, path.parent)
    except ValueError as exc:
        raise ConfigError(f"{path}: '{_TEST_INPUT_DIRS}' {exc}.") from exc


def _validate_trace_deps(value: Any, path: Path) -> None:
    """Package names (strings), or ``"all"`` / ``"none"`` on their own."""
    if isinstance(value, list) and not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{path}: 'trace_deps' entries must be package names (strings).")
    try:
        TraceDeps.parse(value)
    except ValueError as exc:
        raise ConfigError(f"{path}: 'trace_deps' {exc}.") from exc


def _paths_from(flat: Mapping[str, Any], config_path: Path) -> "list[Path]":
    """Resolve a setting's relative paths against ITS OWN config file.

    Not against the working directory: with two tiers in play, a single
    cwd-relative rule silently resolves a project-relative path against
    wherever the user happened to be standing.
    """
    entries = flat.get("io_primitives") or []
    base = config_path.parent
    return [
        Path(entry) if Path(entry).is_absolute() else base / entry
        for entry in entries
    ]


def load_layered_config(
    *,
    repo_root: Path,
    environ: Optional[Mapping[str, str]] = None,
) -> LayeredConfig:
    """Load both tiers, validate each, and merge in ascending precedence.

    A missing file at either tier is not an error — the overwhelmingly common
    case is that neither exists.
    """
    user_path = user_config_path(environ=environ)
    proj_path = project_config_path(repo_root)

    user_flat = _flatten(_read_toml(user_path))
    _validate(user_flat, user_path, is_project=False)
    proj_flat = _flatten(_read_toml(proj_path))
    _validate(proj_flat, proj_path, is_project=True)

    merged = LayeredConfig(
        io_primitives=_paths_from(user_flat, user_path),
        in_repo_io_primitives=_paths_from(proj_flat, proj_path),
    )
    if _TEST_INPUT_DIRS in proj_flat:
        merged.test_input_dirs = _validate_test_input_dirs(
            proj_flat[_TEST_INPUT_DIRS], proj_path.parent,
        )
    for flat in (user_flat, proj_flat):  # ascending: the project tier wins each key it sets
        _apply_merge_settings(merged, flat)
        if "trace_deps" in flat:
            merged.trace_deps = TraceDeps.parse(flat["trace_deps"])
        for setting, value in flat.items():
            if setting.startswith(_BACKENDS_PREFIX):
                merged.backends[setting[len(_BACKENDS_PREFIX):]] = bool(value)
    return merged


def _apply_merge_settings(config: LayeredConfig, flat: Mapping[str, Any]) -> None:
    """Overlay one tier's ``[merge]`` keys on ``config`` (validated already)."""
    if "merge.prefer" in flat:
        config.merge_prefer = tuple(flat["merge.prefer"])
    if "merge.corroborated_confidence" in flat:
        config.merge_corroborated_confidence = float(flat["merge.corroborated_confidence"])
    if "merge.superseded_stub_rank_factor" in flat:
        config.merge_superseded_stub_rank_factor = float(flat["merge.superseded_stub_rank_factor"])
    for setting, value in flat.items():
        if setting.startswith(_MERGE_BY_ATTRIBUTE_PREFIX):
            config.merge_prefer_by_attribute[setting[len(_MERGE_BY_ATTRIBUTE_PREFIX):]] = tuple(value)
